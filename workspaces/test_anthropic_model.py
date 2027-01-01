"""Closed-profile and parser tests for the ADR 0045 Anthropic adapter."""

import asyncio
import base64
import hashlib
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch
from uuid import uuid4

from .model_protocol import MAX_RUN_SECONDS, UNAVAILABLE_TOOL
from .anthropic_model import (
    MODEL,
    OPUS_THINKING_MODEL,
    AnthropicCredentialResolver,
    AnthropicProfileV2,
    AnthropicSSEDecoder,
    AnthropicResponseDenied,
    AnthropicStreamSelectionDenied,
    AnthropicTransport,
    error_category,
    tool_aliases,
)
from .firecracker import ProviderDenied


TOOL = {
    "type": "function",
    "function": {
        "name": "connector.mail.search",
        "description": "Search the admitted mailbox.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
            "additionalProperties": False,
        },
    },
}
CREDENTIAL = {
    "api_key": "sk-ant-secret",
    "provider_workspace": "ws_tenant_a",
    "key_id": "key_a",
    "key_version": 3,
}
TOOL_ALIAS = "connector_mail_search"


def frame(kind, **fields):
    value = {"type": kind, **fields}
    return f"event: {kind}\ndata: {json.dumps(value)}\n\n".encode()


def stream(*blocks, stop="end_turn", input_tokens=12, output_tokens=5, model=MODEL):
    body = frame("message_start", message={
        "id": "msg_1",
        "model": model,
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": 0,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
        },
    })
    for block in blocks:
        body += block
    body += frame("message_delta", delta={"stop_reason": stop, "stop_sequence": None},
                  usage={"output_tokens": output_tokens})
    body += frame("message_stop")
    return body


class AnthropicProfileTests(TestCase):
    def test_credential_resolution_binds_tenant_handle_dispatch_and_generation(self):
        tenant = str(uuid4())
        run = str(uuid4())
        requests = []
        resolver = AnthropicCredentialResolver({
            "tenant": tenant,
            "handle": "custody://tenant/key",
            "provider_workspace": "ws_tenant_a",
            "key_id": "key_a",
            "key_version": 3,
        }, lambda request: requests.append(request) or base64.b64encode(b"sk-ant-secret").decode())
        request_id = str(uuid4())
        credential = resolver({
            "owner": {"tenant": tenant, "subject": str(uuid4()),
                      "workspace": str(uuid4())},
            "run": run,
            "generation": 7,
        }, {"request": request_id, "round": 2})
        self.assertEqual(credential, CREDENTIAL)
        self.assertEqual(requests, [{
            "action": "resolve",
            "handle": "custody://tenant/key",
            "binding": {
                "class": "model-provider-key",
                "owner": {"tenant": tenant},
                "provider": "anthropic",
                "provider_workspace": "ws_tenant_a",
                "key_id": "key_a",
                "key_version": 3,
            },
            "dispatch": run,
            "generation": 7,
            "request": request_id,
            "round": 2,
            "reason": "model.respond",
        }])
        # A later round of the same turn (dispatch and generation) reuses the key without a
        # custody resolve, although each round has its own request identifier, as in a live run.
        grant = {"owner": {"tenant": tenant}, "run": run, "generation": 7}
        self.assertEqual(resolver(grant, {"request": str(uuid4()), "round": 3}), CREDENTIAL)
        self.assertEqual(len(requests), 1)
        # A new turn and a new generation each resolve again, with their own round.
        resolver(dict(grant, run=str(uuid4())), {"request": str(uuid4()), "round": 1})
        resolver(dict(grant, generation=8), {"request": str(uuid4()), "round": 4})
        self.assertEqual([(item["generation"], item["round"]) for item in requests[1:]], [(7, 1), (8, 4)])
        # A refused round drops the held key, so the next round resolves again.
        with self.assertRaises(ProviderDenied):
            resolver({
                "owner": {"tenant": str(uuid4())},
                "run": str(uuid4()),
                "generation": 1,
            }, {"request": str(uuid4()), "round": 1})
        self.assertEqual(len(requests), 3)
        resolver(dict(grant, generation=8), {"request": str(uuid4()), "round": 5})
        self.assertEqual(len(requests), 4)
        # The held key lasts HOLD_SECONDS; the same turn then resolves again.
        clock = [resolver.clock()]
        resolver.clock = lambda: clock[0]
        resolver(dict(grant, generation=8), {"request": str(uuid4()), "round": 6})
        self.assertEqual(len(requests), 4)
        clock[0] += resolver.HOLD_SECONDS
        resolver(dict(grant, generation=8), {"request": str(uuid4()), "round": 7})
        self.assertEqual(len(requests), 5)

        from .denials import diagnostic, from_exception
        for secret in ('', 'not base64!', base64.b64encode(b'x' * 4097).decode()):
            with self.subTest(secret_length=len(secret)):
                resolver.resolve = lambda request, *, _secret=secret: _secret
                with self.assertRaises(ProviderDenied) as caught:
                    resolver({'owner': {'tenant': tenant}, 'run': str(uuid4()), 'generation': 7},
                             {'request': str(uuid4()), 'round': 2})
                self.assertEqual(from_exception(caught.exception), diagnostic('model-credential-unavailable'))

    def test_prefix_messages_tools_and_limits_map_to_the_closed_request(self):
        call_id = str(uuid4())
        context = {
            "instructions": "Host-owned instructions.",
            "messages": [
                {"role": "user", "content": "Search."},
                {"role": "assistant", "content": "I will search."},
                {"role": "assistant", "tool_calls": [{
                    "id": call_id,
                    "type": "function",
                    "function": {"name": "connector.mail.search",
                                 "arguments": {"query": "all"}},
                }]},
                {"role": "tool", "tool_call_id": call_id,
                 "name": "connector.mail.search", "content": "{}"},
            ],
            "tools": [TOOL],
        }
        payload, bound, reserve = AnthropicProfileV2().request(context)
        self.assertEqual(payload["model"], MODEL)
        self.assertEqual(payload["max_tokens"], 16384)
        self.assertEqual(payload["service_tier"], "standard_only")
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(AnthropicProfileV2.context_tokens, 1_000_000)
        self.assertEqual(payload["system"], "Host-owned instructions.")
        self.assertNotIn("system", [message["role"] for message in payload["messages"]])
        self.assertEqual(payload["tools"], [{
            "name": TOOL_ALIAS,
            "description": "Search the admitted mailbox.",
            "input_schema": TOOL["function"]["parameters"],
        }])
        self.assertEqual(payload["tool_name_map"], {TOOL_ALIAS: "connector.mail.search"})
        self.assertEqual([message["role"] for message in payload["messages"]],
                         ["user", "assistant", "user"])
        assistant = payload["messages"][1]["content"]
        self.assertEqual([block["type"] for block in assistant], ["text", "tool_use"])
        self.assertEqual(assistant[1]["name"], TOOL_ALIAS)
        self.assertEqual(payload["messages"][2]["content"][0]["type"], "tool_result")
        self.assertEqual(reserve, bound + 16384)
        self.assertGreaterEqual(bound, 8192)
        # Three 50 KB page reads fit a 131K window at half the bytes; each byte as a token refused them.
        reads = []
        for number in range(3):
            read_id = str(uuid4())
            reads += [{"role": "assistant", "tool_calls": [{"id": read_id, "type": "function", "function": {
                          "name": "connector.mail.search", "arguments": {"query": str(number)}}}]},
                      {"role": "tool", "tool_call_id": read_id, "name": "connector.mail.search",
                       "content": "p" * 50_000}]
        page = {**context, "messages": context["messages"] + reads}
        _payload, bound, _reserve = AnthropicProfileV2(context_tokens=131_072).request(page)
        self.assertLess(bound, 131_072 - 16384)
        from .denials import DiagnosticDenied
        # The provider's count of an earlier round of the turn admits what half the bytes refuse: the counted part at
        # its count and a margin, and what came since at half the bytes. Such a round reserves the whole room, so the
        # real count cannot pass the reserve while the provider takes the request.
        from .bedrock_model import BedrockProfileV2
        from .errors import ProviderDenied
        bedrock = BedrockProfileV2({
            "revision": 3, "label": "Bedrock", "kind": "bedrock", "digest": None,
            "key": {"handle": str(uuid4()), "provider_workspace": "test-server", "key_id": "test", "key_version": 1},
            "base_url": "https://bedrock-runtime.us-east-1.amazonaws.com", "context_tokens": 65_536,
            "model": "anthropic.claude-sonnet-4-5-20250929-v1:0", "max_output_tokens": 16_384, "prompt_cache": True})
        for profile in (AnthropicProfileV2(context_tokens=65_536, max_output_tokens=16_384), bedrock):
            with self.subTest(profile=type(profile).__name__):
                with self.assertRaises(DiagnosticDenied):
                    profile.request(page)
                estimate = profile.request(page, estimate_only=True)
                room = 65_536 - profile.max_output_tokens
                self.assertGreater(estimate, room)
                self.assertEqual(profile.request(page, measured=(30_000, estimate))[1:], (room, 65_536))
                # Append path uses exact provider count + 5% cushion + unmeasured delta without double-taxing.
                self.assertEqual(profile.request(page, measured=(10_000, estimate - 20_000))[1:], (room, 65_536))
                # Shrunk path scales by count/before with a 10% density-shift margin clamped to [0.5, 1.0].
                self.assertEqual(profile.request(page, measured=(40_000, estimate + 20_000))[1:], (room, 65_536))
                for measured in ((room, estimate), (30_000, estimate - 20_000), (estimate, estimate),
                                 (estimate + 10_000, estimate + 20_000)):
                    with self.subTest(measured=measured), self.assertRaises(DiagnosticDenied):
                        profile.request(page, measured=measured)
                # A request that half the bytes admit is the same with a measurement.
                self.assertEqual(profile.request(context, measured=(30_000, estimate)), profile.request(context))
                for invalid in ((0, 5), (5, 0), (5,), [5, 5], (5.0, 5), (True, 5), 0.6):
                    with self.assertRaises(ProviderDenied):
                        profile.request(context, measured=invalid)
        blank, _, _ = AnthropicProfileV2().request({
            "instructions": "Host-owned instructions.",
            "tools": [],
            "messages": [
                {"role": "user", "content": "Search."},
                {"role": "assistant", "content": " \n"},
                {"role": "user", "content": "Try again."},
            ],
        })
        self.assertEqual(blank["messages"][1]["content"], [{"type": "text", "text": "(empty)"}])

    def test_a_result_answered_between_a_rounds_calls_follows_all_of_them(self):
        """Iteration 514's interleaving: every tool_use of the round goes in one
        assistant message, and every tool_result in the user message after it."""
        first, host, last = (str(uuid4()) for _ in range(3))

        def call(call_id):
            return {"role": "assistant", "tool_calls": [{"id": call_id, "type": "function", "function": {
                "name": "connector.mail.search", "arguments": {"query": call_id}}}]}

        def result(call_id):
            return {"role": "tool", "tool_call_id": call_id, "name": "connector.mail.search", "content": call_id}
        payload, _bound, _reserve = AnthropicProfileV2().request({
            "instructions": "Host-owned instructions.", "tools": [TOOL],
            "messages": [{"role": "user", "content": "Search."}, call(first), call(host), result(host),
                         call(last), result(first), result(last)]})
        self.assertEqual([message["role"] for message in payload["messages"]], ["user", "assistant", "user"])
        self.assertEqual([block["id"] for block in payload["messages"][1]["content"]], [first, host, last])
        self.assertEqual([block["tool_use_id"] for block in payload["messages"][2]["content"]],
                         [host, first, last])

    def test_open_history_undeclared_calls_and_profile_extension_fail_closed(self):
        call_id = str(uuid4())
        base = {"instructions": "x", "tools": [TOOL]}
        cases = [
            [{"role": "user", "content": "q"},
             {"role": "assistant", "content": "unfinished"}],
            [{"role": "user", "content": "q"},
             {"role": "assistant", "tool_calls": [{
                 "id": call_id, "type": "function",
                 "function": {"name": "other", "arguments": {}},
             }]}],
        ]
        for messages in cases:
            with self.subTest(messages=messages), self.assertRaises(ProviderDenied):
                AnthropicProfileV2().request({**base, "messages": messages})
        with self.assertRaises(ProviderDenied):
            AnthropicProfileV2().request({**base, "messages": [{"role": "user", "content": "q"}],
                                          "endpoint": "https://other.test"})


    def test_path_variants_never_match_a_wider_path(self):
        """ADR 0120 test 20: the Messages endpoint path is taken as written
        under a prefix; a dot segment, empty segment, encoding, backslash or
        case variant of the suffix is refused."""
        from .anthropic_model import _messages_endpoint
        self.assertEqual(_messages_endpoint("https://h/x/v1/messages"), "https://h/x/v1/messages")
        self.assertEqual(_messages_endpoint("https://api.anthropic.com/v1/messages"), "https://api.anthropic.com/v1/messages")
        for probe in ("https://h/../v1/messages", "https://h/x/../v1/messages", "https://h//v1/messages",
                      "https://h/x//v1/messages", "https://h/%2e%2e/v1/messages", "https://h/%2E%2E/v1/messages",
                      "https://h/x%2F../v1/messages", "https://h/./v1/messages", "https://h/%00/v1/messages",
                      "https://h/x\\v1/messages", "https://h/V1/MESSAGES", "https://h/v1/messages/", "https://h/v1/messages?x=1"):
            with self.subTest(probe=probe), self.assertRaises(ProviderDenied):
                _messages_endpoint(probe)


class AnthropicDecoderTests(TestCase):

    def test_fragmented_text_tool_json_and_usage_become_closed_events(self):
        raw = stream(
            frame("content_block_start", index=0,
                  content_block={"type": "text", "text": ""}),
            frame("content_block_delta", index=0,
                  delta={"type": "text_delta", "text": "I will "}),
            frame("content_block_delta", index=0,
                  delta={"type": "text_delta", "text": "search."}),
            frame("content_block_stop", index=0),
            frame("content_block_start", index=1, content_block={
                "type": "tool_use", "id": "toolu_provider", "name": TOOL_ALIAS,
                "input": {},
            }),
            frame("content_block_delta", index=1,
                  delta={"type": "input_json_delta", "partial_json": '{"query"'}),
            frame("content_block_delta", index=1,
                  delta={"type": "input_json_delta", "partial_json": ':"all"}'}),
            frame("content_block_stop", index=1),
            stop="tool_use",
        )
        decoder = AnthropicSSEDecoder(
            "scope", {TOOL_ALIAS: "connector.mail.search"}, text_batch_seconds=0)
        events = decoder.feed(raw[:51]) + decoder.feed(raw[51:])
        decoder.finish()
        self.assertEqual([event["type"] for event in events], [
            "response.output_text.delta",
            "response.output_text.delta",
            "response.output_item.done",
            "response.completed",
        ])
        call = events[2]["item"]
        self.assertEqual(call["name"], "connector.mail.search")
        self.assertEqual(call["arguments"], {"query": "all"})
        self.assertNotEqual(call["call_id"], "toolu_provider")
        self.assertEqual(events[-1]["response"]["usage"],
                         {"input_tokens": 12, "output_tokens": 5})
        self.assertEqual([event["sequence_number"] for event in events], [0, 1, 2, 3])

    def _tool(self, index, partial):
        # A provider streams long arguments as many small deltas, each under the frame limit.
        return (frame("content_block_start", index=index, content_block={
                    "type": "tool_use", "id": f"toolu_{index}", "name": TOOL_ALIAS, "input": {}})
                + b"".join(frame("content_block_delta", index=index,
                                 delta={"type": "input_json_delta", "partial_json": partial[start:start + 8192]})
                           for start in range(0, max(len(partial), 1), 8192))
                + frame("content_block_stop", index=index))

    def _calls(self, raw):
        decoder = AnthropicSSEDecoder("scope", {TOOL_ALIAS: "connector.mail.search"}, text_batch_seconds=0)
        events = decoder.feed(raw)
        decoder.finish()
        return [e["item"] for e in events if e["type"] == "response.output_item.done"], events[-1]["type"]

    def test_limit_overruns_are_marked_or_dropped_not_fatal(self):
        """The Claude adapter matches the OpenAI-compatible stream (2026-10-03)."""
        from workspaces.model_protocol import MAX_ARGUMENT_BYTES, MAX_TOOL_CALLS
        # A call cut off at max_tokens is marked truncated with no arguments.
        calls, terminal = self._calls(stream(self._tool(0, '{"query": "inv'), stop="max_tokens"))
        self.assertEqual([(c["arguments"], c.get("truncated")) for c in calls], [({}, True)])
        self.assertEqual(terminal, "response.incomplete")
        # A call over the argument bound is marked oversized; a normal one runs.
        big = '{"query": "' + "x" * (MAX_ARGUMENT_BYTES + 10) + '"}'
        calls, terminal = self._calls(stream(self._tool(0, big), self._tool(1, '{"query": "a"}'), stop="tool_use"))
        self.assertEqual([(c["arguments"], c.get("oversized")) for c in calls], [({}, True), ({"query": "a"}, None)])
        # Calls past the per-response bound are dropped unrun.
        calls, terminal = self._calls(stream(*(self._tool(i, '{"query": "%d"}' % i)
                                               for i in range(MAX_TOOL_CALLS + 2)), stop="tool_use"))
        self.assertEqual([c["arguments"]["query"] for c in calls], [str(i) for i in range(MAX_TOOL_CALLS)])
        self.assertEqual(terminal, "response.completed")

    def test_max_tokens_without_a_call_is_an_explicit_incomplete_terminal(self):
        raw = stream(
            frame("content_block_start", index=0,
                  content_block={"type": "text", "text": ""}),
            frame("content_block_delta", index=0,
                  delta={"type": "text_delta", "text": "partial"}),
            frame("content_block_stop", index=0),
            stop="max_tokens",
        )
        decoder = AnthropicSSEDecoder("scope", {}, text_batch_seconds=0)
        events = decoder.feed(raw)
        decoder.finish()
        self.assertEqual(events[-1]["type"], "response.incomplete")

        self.assertEqual(events[-1]["response"]["incomplete_details"], {"reason": "max_output_tokens"})

    def test_a_refused_terminal_names_its_reason_with_a_closed_label(self):
        """Two Claude Sonnet 5 rounds ended on an unsupported terminal (iteration 615)."""
        text = (frame("content_block_start", index=0, content_block={"type": "text", "text": ""})
                + frame("content_block_stop", index=0))
        for stop, code in (("refusal", "unsupported-stop-reason-refusal"),
                           ("pause_turn", "unsupported-stop-reason-pause-turn"),
                           ("model_context_window_exceeded", "unsupported-stop-reason-context-window"),
                           ("stop_sequence", "unsupported-stop-reason-stop-sequence"),
                           ("sk-ant-secret", "unsupported-stop-reason-other")):
            with self.subTest(stop=stop), self.assertRaises(AnthropicResponseDenied) as caught:
                AnthropicSSEDecoder("scope", {}).feed(stream(text, stop=stop))
            self.assertEqual(caught.exception.code, code)
            self.assertNotIn(stop, str(caught.exception).replace(code, ""))
        open_block = frame("content_block_start", index=0, content_block={"type": "text", "text": ""})
        with self.assertRaises(AnthropicResponseDenied) as caught:
            AnthropicSSEDecoder("scope", {}).feed(stream(open_block))
        self.assertEqual(caught.exception.code, "terminal-with-open-block-end-turn")
        self.assertEqual(caught.exception.kind, "text")
        # A stop reason that does not match the calls (Claude Haiku 5.5 in a live run, 2026-11-21).
        # Complete calls under end_turn run; a tool_use stop with text and no call is that answer.
        calls, terminal = self._calls(stream(self._tool(0, '{"query": "a"}'), stop="end_turn"))
        self.assertEqual(([c["arguments"] for c in calls], terminal), ([{"query": "a"}], "response.completed"))
        said = (frame("content_block_start", index=0, content_block={"type": "text", "text": ""})
                + frame("content_block_delta", index=0, delta={"type": "text_delta", "text": "Done."})
                + frame("content_block_stop", index=0))
        calls, terminal = self._calls(stream(said, stop="tool_use"))
        self.assertEqual((calls, terminal), ([], "response.completed"))
        with self.assertRaises(AnthropicResponseDenied) as caught:
            AnthropicSSEDecoder("scope", {}).feed(stream(text, stop="tool_use"))
        self.assertEqual(caught.exception.code, "tool-call-terminal-mismatch")
        # At the output limit an unclosed text block ends with what arrived.
        decoder = AnthropicSSEDecoder("scope", {}, text_batch_seconds=0)
        events = decoder.feed(stream(open_block + frame("content_block_delta", index=0,
                                     delta={"type": "text_delta", "text": "partial"}), stop="max_tokens"))
        decoder.finish()
        self.assertEqual(events[-1]["type"], "response.incomplete")

    def test_a_tool_call_the_output_limit_left_open_runs_nothing_and_is_marked_truncated(self):
        """Iteration 630: Claude Sonnet 5 hit max_tokens inside a tool_use block that never closed."""
        raw = stream(frame("content_block_start", index=0, content_block={
                         "type": "tool_use", "id": "toolu_1", "name": TOOL_ALIAS, "input": {}})
                     + frame("content_block_delta", index=0,
                             delta={"type": "input_json_delta", "partial_json": '{"query": "unfinished'}),
                     stop="max_tokens")
        decoder = AnthropicSSEDecoder("scope", {TOOL_ALIAS: "connector.mail.search"}, text_batch_seconds=0)
        events = decoder.feed(raw)
        decoder.finish()
        calls = [event["item"] for event in events if event["type"] == "response.output_item.done"
                 and event["item"].get("type") == "function_call"]
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0]["truncated"])
        self.assertEqual(calls[0]["arguments"], {})
        self.assertEqual(events[-1]["type"], "response.incomplete")

    def test_prompt_cache_breakpoints_sit_on_host_content_only(self):
        """ADR 0045 amendment 2026-10-07: off by default; when the host enables it,
        one breakpoint ends the system prefix and one marks the newest tool result."""
        from .anthropic_model import AnthropicProfileV2, CACHE_CONTROL, _breakpoints, _validate_payload
        context = {"instructions": "Platform statement.", "tools": [],
                   "messages": [{"role": "user", "content": "Hello"}]}
        plain = AnthropicProfileV2()
        payload, _, _ = plain.request(context)
        self.assertIsInstance(payload["system"], str)
        self.assertEqual(_breakpoints(payload), 0)
        cached = AnthropicProfileV2()
        self.assertTrue(cached.enable_prompt_cache())
        payload, _, _ = cached.request(context)
        self.assertEqual(payload["system"], [{"type": "text", "text": "Platform statement.",
                                              "cache_control": CACHE_CONTROL}])
        _validate_payload(payload, cached)
        with self.assertRaises(ProviderDenied):
            _validate_payload(payload, plain)  # a breakpoint the profile did not enable
        forged = {**payload, "messages": [{"role": "user", "content": [
            {"type": "text", "text": "x", "cache_control": {"type": "ephemeral", "ttl": "1h"}}]}]}
        with self.assertRaises(ProviderDenied):
            _validate_payload(forged, cached)  # never a model- or tenant-chosen lifetime

    def test_prompt_cache_marks_the_newest_and_previous_round_results(self):
        """Iteration 638: a round of parallel calls pushed the last cache entry past the
        provider's 20-block lookback; the previous round's result is marked too."""
        from .anthropic_model import AnthropicProfileV2, _breakpoints, _validate_payload
        tool = {"type": "function", "function": {"name": "connector.mail.search", "parameters": {
            "type": "object", "properties": {}, "additionalProperties": False}}}

        def call(n):
            call_id = str(uuid4())
            return [{"role": "assistant", "tool_calls": [{"id": call_id, "type": "function", "function": {
                        "name": "connector.mail.search", "arguments": {}}}]},
                    {"role": "tool", "tool_call_id": call_id, "name": "connector.mail.search",
                     "content": f"result {n}"}]
        context = {"instructions": "Platform statement.", "tools": [tool],
                   "messages": [{"role": "user", "content": "Find mail"}] + call(1) + call(2) + call(3)}
        profile = AnthropicProfileV2()
        profile.enable_prompt_cache()
        payload, _, _ = profile.request(context)
        _validate_payload(payload, profile)
        self.assertEqual(_breakpoints(payload), 4)
        marked = [block.get("content", block.get("text")) for message in payload["messages"]
                  for block in message["content"] if isinstance(block, dict) and "cache_control" in block]
        # The member's text is marked too, past a runtime block, so the next turn reads the earlier history.
        self.assertEqual(marked[0], "Find mail")
        self.assertEqual(len(marked), 3)
        self.assertNotIn("result 1", json.dumps(marked))
        context["messages"].append({"role": "user", "content": "<platform_runtime>\nModel round 4 of 8.\n</platform_runtime>"})
        payload, _, _ = profile.request(context)
        self.assertEqual([block["text"] for message in payload["messages"] for block in message["content"]
                          if block.get("type") == "text" and "cache_control" in block], ["Find mail"])

    def test_changed_system_sections_are_logged_by_closed_label_only(self):
        from .anthropic_model import _section_label
        self.assertEqual(_section_label("# Tools reachable through tool_search\nThese tools"), "bridged-tools")
        self.assertEqual(_section_label("Host turn budget: at most thirty-two model rounds."), "budget")
        self.assertEqual(_section_label("Our company secret plan for Q4"), "other")

    def test_cache_counters_join_input_only_when_the_request_carried_breakpoints(self):
        cached_usage = {"input_tokens": 100, "output_tokens": 0, "cache_creation_input_tokens": 2000,
                        "cache_read_input_tokens": 30000,
                        "cache_creation": {"ephemeral_5m_input_tokens": 2000, "ephemeral_1h_input_tokens": 0}}
        raw = (frame("message_start", message={"id": "msg_1", "model": MODEL, "usage": cached_usage})
               + frame("content_block_start", index=0, content_block={"type": "text", "text": ""})
               + frame("content_block_delta", index=0, delta={"type": "text_delta", "text": "ok"})
               + frame("content_block_stop", index=0)
               + frame("message_delta", delta={"stop_reason": "end_turn", "stop_sequence": None},
                       usage={"output_tokens": 3})
               + frame("message_stop"))
        decoder = AnthropicSSEDecoder("scope", {}, cache=True)
        events = decoder.feed(raw)
        decoder.finish()
        self.assertEqual(events[-1]["response"]["usage"], {"input_tokens": 32100, "output_tokens": 3})
        self.assertEqual(decoder.cache_usage, {"cache_creation_input_tokens": 2000,
                                               "cache_read_input_tokens": 30000})
        self.assertEqual(events[-1]["response"]["cache"], {"read": 30000, "write": 2000})
        with self.assertRaises(ProviderDenied):
            AnthropicSSEDecoder("scope", {}).feed(raw)
        # A request without breakpoints reports no cache classes.
        plain = (raw.replace(b'"cache_creation_input_tokens": 2000', b'"cache_creation_input_tokens": 0')
                 .replace(b'"cache_read_input_tokens": 30000', b'"cache_read_input_tokens": 0')
                 .replace(b'"ephemeral_5m_input_tokens": 2000', b'"ephemeral_5m_input_tokens": 0'))
        self.assertNotIn("cache", AnthropicSSEDecoder("scope", {}).feed(plain)[-1]["response"])


    def test_tool_use_names_its_direct_caller_and_other_callers_are_refused(self):
        # The live API (2026-09-16) marks each tool call with its caller.
        def call(caller):
            return stream(frame("content_block_start", index=0, content_block={
                "type": "tool_use", "id": "toolu_1", "name": TOOL_ALIAS, "input": {}, "caller": caller})
                + frame("content_block_delta", index=0, delta={"type": "input_json_delta", "partial_json": "{}"})
                + frame("content_block_stop", index=0), stop="tool_use")
        decoder = AnthropicSSEDecoder("scope", {TOOL_ALIAS: "connector.mail.search"})
        events = decoder.feed(call({"type": "direct"}))
        decoder.finish()
        self.assertEqual(events[-1]["type"], "response.completed")
        with self.assertRaisesRegex(ProviderDenied, "unsupported-caller"):
            AnthropicSSEDecoder("scope", {TOOL_ALIAS: "connector.mail.search"}).feed(
                call({"type": "code_execution_20250825", "tool_id": "srvtoolu_1"}))


    def test_a_broken_message_start_is_a_transport_defect_not_another_model(self):
        # Only a reply naming another model is reported as a model mismatch.
        start = {"id": "msg_1", "model": MODEL, "usage": {"input_tokens": 1, "output_tokens": 0}}
        cases = (
            (frame("message_start", message=start) + frame("message_start", message=start), "duplicate-message-start"),
            (frame("message_start", message="not an object"), "invalid-message-start"),
            (frame("message_start", message={**start, "id": ""}), "invalid-message-start"),
            (frame("message_start", message={k: v for k, v in start.items() if k != "id"}), "invalid-message-start"),
            (frame("message_start", message={**start, "model": "claude-other"}), "response-identity-mismatch"),
        )
        for raw, code in cases:
            with self.subTest(code=code), self.assertRaises(ProviderDenied) as caught:
                AnthropicSSEDecoder("scope", {}).feed(raw)
            self.assertEqual(caught.exception.code, code)
            self.assertEqual(caught.exception.diagnostic["code"], "provider-model-mismatch"
                             if code == "response-identity-mismatch" else "provider-response-invalid")

    def test_changed_model_cache_use_server_blocks_and_incomplete_stream_fail_closed(self):
        bad_model = frame("message_start", message={
            "id": "msg_1", "model": "claude-alias",
            "usage": {"input_tokens": 1, "output_tokens": 0},
        })
        cached = frame("message_start", message={
            "id": "msg_1", "model": MODEL,
            "usage": {"input_tokens": 1, "output_tokens": 0,
                      "cache_read_input_tokens": 1},
        })
        server = stream(frame("content_block_start", index=0, content_block={
            "type": "server_tool_use", "id": "srv", "name": "web_search", "input": {},
        }), stop="tool_use")
        unfinished = frame("message_start", message={
            "id": "msg_1", "model": MODEL,
            "usage": {"input_tokens": 1, "output_tokens": 0},
        })
        for raw, finish in ((bad_model, False), (cached, False), (server, False),
                            (unfinished, True)):
            with self.subTest(raw=raw[:40]), self.assertRaises(ProviderDenied):
                decoder = AnthropicSSEDecoder("scope", {})
                decoder.feed(raw)
                if finish:
                    decoder.finish()


    def test_malformed_json_and_unsupported_charges_are_refused(self):
        for usage in ({"input_tokens": True}, {"input_tokens": -1},
                      {"input_tokens": 1, "server_tool_use": {"web_search_requests": 1}},
                      {"input_tokens": 1, "server_tool_use": {"web_search_requests": False}}):
            with self.subTest(usage=usage), self.assertRaises(AnthropicResponseDenied):
                AnthropicSSEDecoder("scope", {}).feed(frame("message_start", message={
                    "id": "msg_1", "model": MODEL, "usage": usage}))
        for raw in (b'event: ping\ndata: {"type":"ping","type":"ping"}\n\n',
                    b'event: ping\ndata: {"type":"ping","metadata":NaN}\n\n'):
            with self.subTest(raw=raw), self.assertRaises(AnthropicResponseDenied):
                AnthropicSSEDecoder("scope", {}).feed(raw)
        for arguments in ('{"query":"first","query":"second"}', '{"query":NaN}', '{"query":1e999}'):
            raw = stream(frame("content_block_start", index=0, content_block={
                "type": "tool_use", "id": "toolu_1", "name": TOOL_ALIAS, "input": {}}),
                frame("content_block_delta", index=0, delta={"type": "input_json_delta", "partial_json": arguments}),
                frame("content_block_stop", index=0), stop="tool_use")
            with self.subTest(arguments=arguments), self.assertRaises(AnthropicResponseDenied):
                AnthropicSSEDecoder("scope", {TOOL_ALIAS: "connector.mail.search"}).feed(raw)
        # Non-thinking streams mark malformed syntax/non-object JSON; ambiguous JSON stays denied.
        for bad_args, should_mark in (('{"query":', True), ('[1,2]', True), ('{"a":1,"a":2}', False),
                                      ('{"x":NaN}', False), ('{"x":1e999}', False)):
            raw_bad = stream(
                frame("content_block_start", index=0, content_block={
                    "type": "tool_use", "id": "toolu_1", "name": TOOL_ALIAS, "input": {}}),
                frame("content_block_delta", index=0, delta={"type": "input_json_delta", "partial_json": bad_args}),
                frame("content_block_stop", index=0), stop="tool_use")
            dec = AnthropicSSEDecoder("scope", {TOOL_ALIAS: "connector.mail.search"}, text_batch_seconds=0)
            with self.subTest(bad_args=bad_args):
                if should_mark:
                    evts = dec.feed(raw_bad)
                    dec.finish()
                    item = evts[0]["item"]
                    self.assertEqual((item["name"], item["arguments"], item["malformed"]),
                                     ("connector.mail.search", {}, True))
                else:
                    with self.assertRaises(AnthropicResponseDenied):
                        dec.feed(raw_bad)
        # CRLF and bare CR SSE terminators decode across chunk boundaries.
        for sep, line_sep in (("\r\n\r\n", "\r\n"), ("\r\r", "\r")):
            with self.subTest(sse_sep=sep):
                def _f(kind, _ls=line_sep, _s=sep, **fields):
                    return f"event: {kind}{_ls}data: {json.dumps({'type': kind, **fields})}{_s}".encode()
                raw_sep = (
                    _f("message_start", message={"id": "msg_1", "model": MODEL, "usage": {"input_tokens": 10, "output_tokens": 0}})
                    + _f("content_block_start", index=0, content_block={"type": "text", "text": ""})
                    + _f("content_block_delta", index=0, delta={"type": "text_delta", "text": "hello"})
                    + _f("content_block_stop", index=0)
                    + _f("message_delta", delta={"stop_reason": "end_turn", "stop_sequence": None}, usage={"output_tokens": 4})
                    + _f("message_stop")
                )
                dec, evts = AnthropicSSEDecoder("scope", {}, text_batch_seconds=0), []
                for start in range(0, len(raw_sep), 7):
                    evts.extend(dec.feed(raw_sep[start:start + 7]))
                dec.finish()
                self.assertEqual(([e["type"] for e in evts], evts[0]["delta"]),
                                 (["response.output_text.delta", "response.completed"], "hello"))
        # Retryable SSE errors before output become retryable refusals; late/non-retryable stay fatal.
        from .model_ledger import retryable_provider_refusal
        for err_type, expected_status in (("overloaded_error", 529), ("api_error", 500), ("rate_limit_error", 429)):
            with self.subTest(err_type=err_type), self.assertRaises(AnthropicStreamSelectionDenied) as caught:
                AnthropicSSEDecoder("scope", {}).feed(frame("error", error={"type": err_type, "message": "transient"}))
            self.assertEqual((caught.exception.status, retryable_provider_refusal(caught.exception)),
                             (expected_status, True))
        started = AnthropicSSEDecoder("scope", {})
        started.feed(frame("message_start", message={"id": "msg_1", "model": MODEL, "usage": {"input_tokens": 1, "output_tokens": 0}})
                     + frame("content_block_start", index=0, content_block={"type": "text", "text": ""}))
        for dec_obj, err_type in ((started, "overloaded_error"), (AnthropicSSEDecoder("scope", {}), "invalid_request_error")):
            with self.assertRaises(AnthropicResponseDenied):
                dec_obj.feed(frame("error", error={"type": err_type, "message": "fatal"}))

    def test_invalid_sequence_and_noninteger_indices_fail(self):
        start = frame("content_block_start", index=0, content_block={"type": "text", "text": ""})
        stop = frame("content_block_stop", index=0)
        for blocks in ((start, stop, stop),
                       (start, stop, frame("content_block_delta", index=0, delta={"type": "text_delta", "text": "late"})),
                       (start, frame("content_block_stop", index=False)),
                       (start, frame("content_block_delta", index=[], delta={"type": "text_delta", "text": "bad"}))):
            with self.subTest(blocks=blocks), self.assertRaises(AnthropicResponseDenied):
                AnthropicSSEDecoder("scope", {}).feed(stream(*blocks))


    def test_tool_names_are_readable_where_the_provider_grammar_allows(self):
        """Iteration268: a model shown only opaque digests named a tool it had
        not been given, and the turn ended before any tool ran."""
        digest = lambda name: "ap_" + hashlib.sha256(name.encode()).hexdigest()[:32]
        aliases = tool_aliases(["read_file", "tool_search", "connector.mail.search",
                                "a.b", "a_b", "x" * 65, "\u00e9"])
        self.assertEqual(aliases["read_file"], "read_file")
        self.assertEqual(aliases["tool_search"], "tool_search")
        self.assertEqual(aliases["connector.mail.search"], "connector_mail_search")
        # Two host names that read the same are both shown as digests.
        self.assertEqual(aliases["a.b"], digest("a.b"))
        self.assertEqual(aliases["a_b"], digest("a_b"))
        self.assertEqual(aliases["x" * 65], "x" * 64)
        self.assertEqual(aliases["\u00e9"], "_")
        self.assertEqual(len(set(aliases.values())), len(aliases))

    def test_a_refused_tool_start_names_the_failed_check(self):
        declared = {TOOL_ALIAS: "connector.mail.search"}
        cases = (
            ({"type": "tool_use", "id": "toolu_1", "name": "calendar_list", "input": {}},
             "tool-start-name-undeclared"),
            ({"type": "tool_use", "id": "toolu_1", "name": TOOL_ALIAS, "input": {"query": "private"}},
             "tool-start-input-not-empty"),
            ({"type": "tool_use", "id": "", "name": TOOL_ALIAS, "input": {}}, "tool-start-id-invalid"),
            ({"type": "tool_use", "name": TOOL_ALIAS, "input": {}}, "tool-start-fields-missing"),
        )
        for block, reason in cases:
            with self.subTest(reason=reason):
                with self.assertRaises(AnthropicResponseDenied) as caught:
                    AnthropicSSEDecoder("scope", declared).feed(
                        stream(frame("content_block_start", index=0, content_block=block)))
                self.assertEqual(caught.exception.code, reason)
                self.assertEqual(caught.exception.kind, "tool_use")
                self.assertNotIn("calendar_list", str(caught.exception))
                self.assertNotIn("private", str(caught.exception))

    def test_undeclared_tool_name_uses_declared_bridge_without_granting_authority(self):
        def response(model):
            return stream(
                frame("content_block_start", index=0, content_block={
                    "type": "tool_use", "id": "toolu_provider", "name": "connector.mail.search", "input": {}}),
                frame("content_block_delta", index=0,
                      delta={"type": "input_json_delta", "partial_json": '{"query":"all"}'}),
                frame("content_block_stop", index=0), stop="tool_use", model=model)
        # A thinking model takes the same bridge (Claude Sonnet 5.5 called hidden tools directly).
        for array, model in ((False, MODEL), (True, MODEL), (False, OPUS_THINKING_MODEL)):
            with self.subTest(array=array, model=model):
                decoder = AnthropicSSEDecoder("scope", {"tool_call": "tool_call"},
                                              bridge_array=array, model=model)
                events = decoder.feed(response(model))
                decoder.finish()
                call = next(event["item"] for event in events
                            if event["type"] == "response.output_item.done")
                self.assertEqual(call["name"], "tool_call")
                target = {"name": "connector.mail.search", "arguments": {"query": "all"}}
                self.assertEqual(call["arguments"], {"calls": [target]} if array else target)
        # Without the bridge there is no declared route for a corrective result.
        for declared, model in (({}, MODEL), ({}, OPUS_THINKING_MODEL)):
            with self.subTest(model=model, declared=declared):
                with self.assertRaises(AnthropicResponseDenied) as caught:
                    AnthropicSSEDecoder("scope", declared, model=model).feed(response(model))
                self.assertEqual(caught.exception.code, "tool-start-name-undeclared")
        # With the host's reserved tool closed, the call reaches the broker under that name, with
        # no arguments and none of the model's own name, so the host refuses it and the turn goes on.
        for model in (MODEL, OPUS_THINKING_MODEL):
            with self.subTest(model=model, reserved=True):
                decoder = AnthropicSSEDecoder("scope", {}, model=model, closed_tools=(UNAVAILABLE_TOOL,))
                events = decoder.feed(response(model))
                decoder.finish()
                call = next(event["item"] for event in events if event["type"] == "response.output_item.done")
                self.assertEqual((call["name"], call["arguments"]), (UNAVAILABLE_TOOL, {}))
                self.assertNotIn("gmail", json.dumps(events))
                self.assertNotIn("query", json.dumps(events))
        # A closed tool reaches the broker under its own name, so the host can refuse it.
        closed = AnthropicSSEDecoder("scope", {}, closed_tools=("connector.mail.search",))
        events = closed.feed(response(MODEL))
        closed.finish()
        call = next(event["item"] for event in events if event["type"] == "response.output_item.done")
        self.assertEqual((call["name"], call["arguments"]), ("connector.mail.search", {"query": "all"}))
        # Its call stays in the history of the later rounds, and the provider is not offered it.
        identifier = str(uuid4())
        context = {"instructions": "x", "tools": [], "messages": [
            {"role": "user", "content": "first"},
            {"role": "assistant", "tool_calls": [{"id": identifier, "type": "function", "function": {
                "name": "read_file", "arguments": {}}}]},
            {"role": "tool", "tool_call_id": identifier, "name": "read_file", "content": "Nothing ran."},
            {"role": "user", "content": "next"}]}
        profile = AnthropicProfileV2()
        with self.assertRaises(ProviderDenied):
            profile.request(context)
        payload = profile.request(context, closed_tools=("read_file",))[0]
        self.assertEqual(payload["closed_tool_names"], ["read_file"])
        self.assertNotIn("tools", payload)
        with self.assertRaises(ProviderDenied):
            profile.request(context, closed_tools=("read file",))


    def test_opus_thinking_requires_signature_and_never_becomes_visible_text(self):
        signature = "signed-hidden-reasoning"
        raw = stream(
            frame("content_block_start", index=0,
                  content_block={"type": "thinking", "thinking": "", "signature": ""}),
            frame("content_block_delta", index=0,
                  delta={"type": "thinking_delta", "thinking": ""}),
            frame("content_block_delta", index=0,
                  delta={"type": "signature_delta", "signature": signature}),
            frame("content_block_stop", index=0),
            frame("content_block_start", index=1,
                  content_block={"type": "tool_use", "id": "toolu_native", "name": TOOL_ALIAS,
                                 "input": {}}),
            frame("content_block_delta", index=1,
                  delta={"type": "input_json_delta", "partial_json": '{"query":"all"}'}),
            frame("content_block_stop", index=1),
            stop="tool_use", model=OPUS_THINKING_MODEL)
        decoder = AnthropicSSEDecoder("scope", {TOOL_ALIAS: "connector.mail.search"},
                                     model=OPUS_THINKING_MODEL)
        events = decoder.feed(raw)
        decoder.finish()
        self.assertEqual([event["type"] for event in events],
                         ["response.output_item.done", "response.completed"])
        self.assertNotIn(signature, json.dumps(events))
        self.assertEqual(decoder.provider_blocks[0],
                         {"type": "thinking", "thinking": "", "signature": signature})
        call_id = events[0]["item"]["call_id"]
        self.assertEqual(decoder.call_mappings[call_id]["provider_id"], "toolu_native")
        missing = raw.replace(signature.encode(), b"")
        with self.assertRaises(AnthropicResponseDenied) as caught:
            AnthropicSSEDecoder("scope", {TOOL_ALIAS: "connector.mail.search"},
                                model=OPUS_THINKING_MODEL).feed(missing)
        self.assertEqual(caught.exception.code, "missing-thinking-signature")

    def test_opus_profile_replays_exact_provider_blocks_and_native_tool_id(self):
        profile = AnthropicProfileV2(model=OPUS_THINKING_MODEL, version="opus-thinking-test")
        first, _, _ = profile.request({"instructions": "fixed", "messages": [
            {"role": "user", "content": "Search."}], "tools": [TOOL]})
        self.assertNotIn("thinking", first)
        self.assertEqual(first["max_tokens"], 16384)
        self.assertEqual(first["output_config"], {"effort": "medium"})
        # Smaller legacy ceilings keep low effort so visible output retains room.
        small, _, _ = AnthropicProfileV2(model=OPUS_THINKING_MODEL, version="opus-small-test",
                                         max_output_tokens=4096).request(
            {"instructions": "fixed", "messages": [{"role": "user", "content": "Search."}], "tools": [TOOL]})
        self.assertEqual((small["max_tokens"], small["output_config"]), (4096, {"effort": "low"}))
        # Sonnet 5.5 refuses thinking disabled too.
        sonnet, _, _ = AnthropicProfileV2(model="claude-sonnet-5-5", version="sonnet-thinking-test").request(
            {"instructions": "fixed", "messages": [{"role": "user", "content": "Search."}], "tools": [TOOL]})
        self.assertEqual((sonnet.get("thinking"), sonnet["output_config"]), (None, {"effort": "medium"}))
        # A recorded capability decides, not the model list.
        for model, recorded, expected in (("claude-new-model", "required", True), (OPUS_THINKING_MODEL, "optional", False)):
            self.assertEqual(AnthropicProfileV2(model=model, version="t", thinking=recorded).preserves_thinking, expected)
        # An administrator's level turns thinking on at that level; `none` turns it off where the model allows it.
        high = AnthropicProfileV2(model="claude-new-model", version="t", thinking="optional", effort="high")
        payload, _, _ = high.request({"instructions": "fixed", "messages": [
            {"role": "user", "content": "Search."}], "tools": [TOOL]})
        self.assertEqual((high.preserves_thinking, payload.get("thinking"), payload["output_config"]),
                         (True, None, {"effort": "high"}))
        from .anthropic_model import _validate_payload
        _validate_payload(payload, high)
        off = AnthropicProfileV2(model="claude-new-model", version="t", thinking="optional", effort="none")
        self.assertFalse(off.preserves_thinking)
        with self.assertRaises(ProviderDenied):
            AnthropicProfileV2(model=OPUS_THINKING_MODEL, version="t", thinking="required", effort="none")
        call_id = str(uuid4())
        native = "toolu_native"
        blocks = [
            {"type": "thinking", "thinking": "", "signature": "signed-hidden-reasoning"},
            {"type": "text", "text": "I will search."},
            {"type": "tool_use", "id": native, "name": TOOL_ALIAS,
             "input": {"query": "all"}},
        ]
        profile.remember_tool_response(blocks, {call_id: {
            "provider_id": native, "name": "connector.mail.search", "alias": TOOL_ALIAS,
            "arguments": {"query": "all"}}})
        messages = [{"role": "user", "content": "Search."},
                    {"role": "assistant", "content": "I will search."},
                    {"role": "assistant", "tool_calls": [{"id": call_id,
                        "type": "function", "function": {"name": "connector.mail.search",
                                                       "arguments": {"query": "all"}}}]},
                    {"role": "tool", "tool_call_id": call_id,
                     "name": "connector.mail.search", "content": "found"}]
        second, _, _ = profile.request({"instructions": "fixed", "messages": messages,
                                        "tools": [TOOL]})
        self.assertEqual(second["messages"][1]["content"], blocks)
        self.assertEqual(second["messages"][2]["content"][0]["tool_use_id"], native)
        # ADR 0289: a profile that replays its thinking caches too, and no breakpoint lands on a thinking block.
        from .anthropic_model import CACHE_CONTROL
        self.assertTrue(profile.enable_prompt_cache())
        cached, _, _ = profile.request({"instructions": "fixed", "messages": messages, "tools": [TOOL]})
        self.assertEqual(([block.get("cache_control") for block in cached["messages"][1]["content"]],
                          cached["messages"][2]["content"][0]["cache_control"]), ([None, None, None], CACHE_CONTROL))
        _validate_payload(cached, profile)
        profile.prompt_cache = False
        # A later round's text keeps the broker's paragraph break in history; the replay restores the model's.
        separated = [messages[0], {"role": "assistant", "content": "\n\nI will search."}, *messages[2:]]
        third, _, _ = profile.request({"instructions": "fixed", "messages": separated, "tools": [TOOL]})
        self.assertEqual(third["messages"][1]["content"], blocks)
        self.assertNotIn("signed-hidden-reasoning", json.dumps(messages))
        changed = [dict(item) for item in messages]
        changed[2] = {"role": "assistant", "tool_calls": [{"id": call_id,
            "type": "function", "function": {"name": "connector.mail.search",
                                           "arguments": {"query": "different"}}}]}
        with self.assertRaises(ProviderDenied):
            profile.request({"instructions": "fixed", "messages": changed, "tools": [TOOL]})
        # Claude 5.6 refuses its own thinking when anything before it changed. The thinking stays while the request
        # only grows, and what no longer matches is left out: it, all before it, and never one between two others.
        bound = AnthropicProfileV2(model=OPUS_THINKING_MODEL, version="t")
        bound.enable_prompt_cache()
        note = {"role": "user", "content": "<platform_runtime>\nRound 1.\n</platform_runtime>"}
        history, kept = [{"role": "user", "content": "Search."}, note], []

        def sent(items):
            wire = bound.request({"instructions": "fixed", "messages": items, "tools": [TOOL]})[0]
            _validate_payload(wire, bound)
            return wire, [block["signature"] for message in wire["messages"] for block in message["content"]
                          if block["type"] == "thinking"]

        for step in ("one", None, "three"):  # The second response has no thinking.
            wire, seen = sent(history)
            self.assertEqual(seen, kept)
            kept = kept + [step] * bool(step)
            call = {"name": "connector.mail.search", "arguments": {"query": str(step)}}
            bound.remember_tool_response(
                [{"type": "thinking", "thinking": "", "signature": step}] * bool(step)
                + [{"type": "tool_use", "id": f"toolu_{step}", "name": TOOL_ALIAS, "input": call["arguments"]}],
                {(key := str(uuid4())): {"provider_id": f"toolu_{step}", "alias": TOOL_ALIAS, **call}}, wire)
            history = history + [{"role": "assistant", "tool_calls": [{"id": key, "type": "function", "function": call}]},
                                 {"role": "tool", "tool_call_id": key, "name": call["name"], "content": f"found {step}"}]
        self.assertEqual(sent(history)[1], ["one", "three"])
        self.assertEqual(sent([history[0], *history[2:]])[1], [])
        shortened = [*history[:3], {**history[3], "content": "cleared"}, *history[4:]]
        wire, seen = sent(shortened)
        self.assertEqual((seen, [message["role"] for message in wire["messages"]]),
                         ([], ["user", "assistant"] * 3 + ["user"]))
        self.assertEqual(sent(history)[1], ["one", "three"])  # A trial request changes nothing.
        bound.remember_tool_response([{"type": "tool_use", "id": "toolu_x", "name": TOOL_ALIAS, "input": {}}],
                                     {str(uuid4()): {"provider_id": "toolu_x", "alias": TOOL_ALIAS, **call}}, wire)
        self.assertEqual(sent(history)[1], [])  # A response came without it, so it stays out.
        # A bridged call replays its exact block, which keeps the model's own tool name.
        bridge = {"type": "function", "function": {"name": "tool_call", "description": "Call a deferred tool.",
                  "parameters": {"type": "object", "additionalProperties": False,
                                 "properties": {"name": {"type": "string"},
                                                "arguments": {"type": "object", "additionalProperties": True}},
                                 "required": ["name", "arguments"]}}}
        thinking = AnthropicProfileV2(model="claude-sonnet-5-5", version="sonnet-thinking-test")
        bridged, target = str(uuid4()), {"name": "connector.mail.search", "arguments": {"query": "all"}}
        provider = [{"type": "thinking", "thinking": "", "signature": "signed"},
                    {"type": "tool_use", "id": native, "name": "connector.mail.search", "input": {"query": "all"}}]
        thinking.remember_tool_response(provider, {bridged: {
            "provider_id": native, "name": "tool_call", "alias": "connector.mail.search",
            "arguments": target, "undeclared": True}})
        history = [{"role": "user", "content": "Search."},
                   {"role": "assistant", "tool_calls": [{"id": bridged, "type": "function",
                                                         "function": {"name": "tool_call", "arguments": target}}]},
                   {"role": "tool", "tool_call_id": bridged, "name": "tool_call", "content": "found"}]
        replayed, _, _ = thinking.request({"instructions": "fixed", "messages": history, "tools": [bridge]})
        self.assertEqual(replayed["messages"][1]["content"], provider)
        # Non-empty thinking and signature deltas append incrementally to seeded values.
        seeded = stream(
            frame("content_block_start", index=0, content_block={"type": "thinking", "thinking": "seed ", "signature": "sig-0"}),
            frame("content_block_delta", index=0, delta={"type": "thinking_delta", "thinking": "step"}),
            frame("content_block_delta", index=0, delta={"type": "signature_delta", "signature": "-1"}),
            frame("content_block_delta", index=0, delta={"type": "signature_delta", "signature": "-2"}),
            frame("content_block_stop", index=0),
            frame("content_block_start", index=1, content_block={"type": "tool_use", "id": "toolu_1", "name": TOOL_ALIAS, "input": {}}),
            frame("content_block_delta", index=1, delta={"type": "input_json_delta", "partial_json": '{"query":"x"}'}),
            frame("content_block_stop", index=1), stop="tool_use", model=OPUS_THINKING_MODEL)
        dec = AnthropicSSEDecoder("scope", {TOOL_ALIAS: "connector.mail.search"}, model=OPUS_THINKING_MODEL)
        evts = dec.feed(seeded)
        dec.finish()
        self.assertEqual((evts[-1]["type"], dec.provider_blocks[0]),
                         ("response.completed", {"type": "thinking", "thinking": "seed step", "signature": "sig-0-1-2"}))
        # An empty signature_delta on a seeded thinking block must keep the seeded signature.
        empty_sig = stream(
            frame("content_block_start", index=0, content_block={"type": "thinking", "thinking": "seed", "signature": "keep-sig"}),
            frame("content_block_delta", index=0, delta={"type": "signature_delta", "signature": ""}),
            frame("content_block_stop", index=0),
            frame("content_block_start", index=1, content_block={"type": "tool_use", "id": "toolu_2", "name": TOOL_ALIAS, "input": {}}),
            frame("content_block_delta", index=1, delta={"type": "input_json_delta", "partial_json": '{"query":"x"}'}),
            frame("content_block_stop", index=1), stop="tool_use", model=OPUS_THINKING_MODEL)
        dec = AnthropicSSEDecoder("scope", {TOOL_ALIAS: "connector.mail.search"}, model=OPUS_THINKING_MODEL)
        evts = dec.feed(empty_sig)
        dec.finish()
        self.assertEqual((evts[-1]["type"], dec.provider_blocks[0]["signature"]), ("response.completed", "keep-sig"))
        # THINKING_REPLAY_LIMIT denies explicitly instead of dropping/evicting mid-loop blocks.
        from .anthropic_bedrock_common import THINKING_REPLAY_LIMIT
        bounded = AnthropicProfileV2(model=OPUS_THINKING_MODEL, version="opus-bound")
        half_sig = THINKING_REPLAY_LIMIT // 2 - 200
        for i in range(2):
            bounded.remember_tool_response([{"type": "thinking", "thinking": "", "signature": f"{i}" * half_sig}],
                                           {str(uuid4()): {"provider_id": f"tu_{i}", "name": "connector.mail.search", "alias": TOOL_ALIAS, "arguments": {}}})
        for prof, size in ((bounded, half_sig), (AnthropicProfileV2(model=OPUS_THINKING_MODEL, version="opus-big"), THINKING_REPLAY_LIMIT + 10)):
            with self.assertRaises(ProviderDenied):
                prof.remember_tool_response([{"type": "thinking", "thinking": "", "signature": "z" * size}],
                                            {str(uuid4()): {"provider_id": "tu_x", "name": "t", "alias": "t", "arguments": {}}})


class AnthropicTransportTests(IsolatedAsyncioTestCase):
    def session_for(self, body, status=200, content_type="text/event-stream", headers=None):
        seen = []

        class Response:
            def __init__(self):
                self.status = status
                self.content_type = content_type
                self.headers = headers or {}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

            @property
            def content(self):
                return self

            async def iter_chunked(self, count):
                for start in range(0, len(body), 41):
                    yield body[start:start + 41]

        class Session:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

            def post(self, url, **kwargs):
                seen.append((url, kwargs))
                return Response()

        return Session(), seen


    async def test_opus_stream_keeps_thinking_only_in_the_turn_local_profile(self):
        profile = AnthropicProfileV2(model=OPUS_THINKING_MODEL, version="opus-thinking-test")
        payload, _, _ = profile.request({"instructions": "fixed", "messages": [
            {"role": "user", "content": "Search."}], "tools": [TOOL]})
        body = stream(
            frame("content_block_start", index=0,
                  content_block={"type": "thinking", "thinking": "", "signature": ""}),
            frame("content_block_delta", index=0,
                  delta={"type": "thinking_delta", "thinking": ""}),
            frame("content_block_delta", index=0,
                  delta={"type": "signature_delta", "signature": "private-signature"}),
            frame("content_block_stop", index=0),
            frame("content_block_start", index=1,
                  content_block={"type": "tool_use", "id": "toolu_native", "name": TOOL_ALIAS,
                                 "input": {}}),
            frame("content_block_delta", index=1,
                  delta={"type": "input_json_delta", "partial_json": '{"query":"all"}'}),
            frame("content_block_stop", index=1),
            stop="tool_use", model=OPUS_THINKING_MODEL)
        session, seen = self.session_for(body)
        transport = AnthropicTransport(profile=profile)
        with patch("workspaces.anthropic_model.aiohttp.ClientSession", return_value=session) as opened:
            events = [event async for event in transport.events(payload, dict(CREDENTIAL))]
            self.assertTrue(await transport.settle(timeout=5))
        self.assertGreater(opened.call_args.kwargs["timeout"].total, MAX_RUN_SECONDS)
        self.assertNotIn("private-signature", json.dumps(events))
        self.assertNotIn("thinking", seen[0][1]["json"])
        call_id = events[0]["item"]["call_id"]
        self.assertEqual(profile._tool_replay[call_id]["blocks"][0]["signature"],
                         "private-signature")
        with self.assertRaises(ProviderDenied):
            [event async for event in transport.events(
                {**payload, "thinking": {"type": "disabled"}}, dict(CREDENTIAL))]

    async def test_non_stream_response_retains_only_status_or_fixed_content_type_diagnostic(self):
        payload, _, _ = AnthropicProfileV2().request({
            "instructions": "x", "messages": [{"role": "user", "content": "hi"}], "tools": [],
        })
        for status, content_type, expected in (
            (401, "application/json", "Anthropic returned HTTP 401 instead of the selected stream."),
            (429, "application/json", "Anthropic returned HTTP 429 instead of the selected stream."),
            (200, "application/json", "Anthropic returned HTTP 200 without the selected event stream."),
        ):
            with self.subTest(status=status, content_type=content_type):
                session, _ = self.session_for(b"secret-provider-error", status, content_type)
                transport = AnthropicTransport()
                with patch("workspaces.anthropic_model.aiohttp.ClientSession", return_value=session):
                    with self.assertRaises(AnthropicStreamSelectionDenied) as caught:
                        await anext(transport.events(payload, CREDENTIAL))
                    self.assertTrue(await transport.settle(timeout=5))
                self.assertEqual(str(caught.exception), expected)
                self.assertEqual(caught.exception.status, status)
                self.assertEqual(caught.exception.reason, "content-type" if status == 200 else "http-status")
                self.assertEqual(caught.exception.category, "unclassified")
                self.assertEqual(caught.exception.no_effect, 400 <= status < 500)
                self.assertNotIn("secret-provider-error", str(caught.exception))
                self.assertNotIn(CREDENTIAL["api_key"], str(caught.exception))
        session, _ = self.session_for(b'{"type":"error","error":{"type":"rate_limit_error"}}', 429,
                                      "application/json", headers={"retry-after": "7"})
        transport = AnthropicTransport()
        with patch("workspaces.anthropic_model.aiohttp.ClientSession", return_value=session):
            with self.assertRaises(AnthropicStreamSelectionDenied) as caught:
                await anext(transport.events(payload, CREDENTIAL))
            self.assertTrue(await transport.settle(timeout=5))
        self.assertEqual((caught.exception.status, caught.exception.category, caught.exception.retry_after),
                         (429, "rate-limit", 7.0))


    def test_error_categories_are_closed_for_fields_and_untrusted_bodies(self):
        def body(message):
            return json.dumps({"type": "error", "error": {
                "type": "invalid_request_error", "message": message,
            }}).encode()

        self.assertEqual(error_category(body("tools.3.input_schema: rejected")), "tools-field")
        self.assertEqual(error_category(body("thinking.type: rejected")), "thinking-field")
        self.assertEqual(error_category(body("This model does not support the requested option")), "model-field")
        self.assertEqual(error_category(body("Your workspace spend limit has been reached")), "usage-limit")
        self.assertEqual(error_category(body("The prompt is too long")), "context-limit")
        self.assertEqual(error_category(json.dumps({"type": "error", "error": {
            "type": "invalid_request_error", "message": "private detail",
            "details": {"error_code": "enforced_spend_limit_reached"},
        }}).encode()), "usage-limit")
        self.assertEqual(error_category(body("private message mentioning tools")), "invalid-request-other")
        self.assertEqual(error_category(b"not json"), "unclassified")
        self.assertEqual(error_category(body("x" * 5000)), "unclassified")

    async def test_missing_credentials_and_caller_selected_parameters_are_denied(self):
        payload, _, _ = AnthropicProfileV2().request({
            "instructions": "x",
            "messages": [{"role": "user", "content": "hi"}],
            "tools": [],
        })
        for credential in (None, {"api_key": "secret"}):
            with self.subTest(credential=credential), self.assertRaises(ProviderDenied):
                await anext(AnthropicTransport().events(payload, credential))
        for changed in ({"endpoint": "https://other.test"}, {"model": "alias"},
                        {"service_tier": "priority"}):
            with self.subTest(changed=changed), self.assertRaises(ProviderDenied):
                await anext(AnthropicTransport().events({**payload, **changed}, CREDENTIAL))


class AnthropicImageTests(TestCase):
    """ADR 0141 amendment 2026-10-09: a member's images go before their text."""

    def test_a_user_message_with_images_sends_image_blocks_first(self):
        image = {"media_type": "image/png", "data": base64.b64encode(b"\x89PNG...").decode()}
        payload, _bound, _reserve = AnthropicProfileV2().request({
            "instructions": "Be brief.", "tools": [],
            "messages": [{"role": "user", "content": "What is this?", "images": [image]}]})
        self.assertTrue(AnthropicProfileV2.accepts_images)
        self.assertEqual(payload["messages"][0]["content"][0],
                         {"type": "image", "source": {"type": "base64", **image}})
        self.assertEqual(payload["messages"][0]["content"][-1]["type"], "text")

    def test_invalid_images_and_assistant_images_are_refused(self):
        good = {"media_type": "image/png", "data": "iVBORw0KGgo="}
        for message in ({"role": "user", "content": "x", "images": [{**good, "media_type": "image/svg+xml"}]},
                        {"role": "user", "content": "x", "images": [{**good, "data": "not base64!"}]},
                        {"role": "user", "content": "x", "images": [good] * 5},
                        {"role": "assistant", "content": "x", "images": [good]}):
            with self.subTest(message=message), self.assertRaises(ProviderDenied):
                AnthropicProfileV2().request({"instructions": "x", "tools": [], "messages": [
                    {"role": "user", "content": "first"}, message] if message["role"] == "assistant" else [message]})


class AnthropicConnectionTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from aiohttp import web
        self.web = web
        self.requests = []
        self.connections = []
        self.status = 200
        self.hold = False
        self.abort = False
        self.release = asyncio.Event()
        self.body = stream(
            frame("content_block_start", index=0, content_block={"type": "text", "text": ""}),
            frame("content_block_delta", index=0, delta={"type": "text_delta", "text": "ok"}),
            frame("content_block_stop", index=0))
        app = web.Application()
        app.router.add_post('/v1/messages', self.respond)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        from aiohttp.test_utils import unused_port
        port = unused_port()
        site = web.TCPSite(self.runner, '127.0.0.1', port)
        await site.start()
        self.endpoint = f'http://127.0.0.1:{port}/v1/messages'
        self.payload, _, _ = AnthropicProfileV2().request({
            'instructions': 'PRIVATE PROMPT', 'messages': [{'role': 'user', 'content': 'hi'}], 'tools': []})
        self.transports = []

    async def asyncTearDown(self):
        self.release.set()
        for transport in self.transports:
            self.assertTrue(await transport.settle(timeout=5))
        await self.runner.cleanup()

    def transport(self):
        transport = AnthropicTransport(endpoint=self.endpoint, text_batch_seconds=0)
        self.transports.append(transport)
        return transport

    async def respond(self, request):
        self.connections.append(request.transport)
        self.requests.append({'key': request.headers.get('x-api-key'),
                              'cookie': request.headers.get('Cookie'), 'body': await request.json()})
        if self.abort:
            request.transport.abort()
            return self.web.Response()
        if self.status != 200:
            return self.web.Response(status=self.status, text='PRIVATE provider error')
        response = self.web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
        response.set_cookie('private', 'provider-cookie')
        await response.prepare(request)
        if self.hold:
            # Let the consumer stop after text while the provider still computes.
            split = self.body.index(b'event: content_block_stop')
            await response.write(self.body[:split])
            await self.release.wait()
            await response.write(self.body[split:])
        else:
            await response.write(self.body)
        await response.write_eof()
        return response

    async def consume(self, transport, credential=None):
        return [event async for event in transport.events(self.payload, credential or CREDENTIAL)]

    async def test_reuses_socket_but_not_credentials_or_cookies_and_closes_on_settlement(self):
        transport = self.transport()
        first = await self.consume(transport)
        rotated = {**CREDENTIAL, 'api_key': 'new-secret', 'key_version': 4}
        second = await self.consume(transport, rotated)
        self.assertEqual(first, second)
        self.assertIs(self.connections[0], self.connections[1])
        self.assertEqual([row['key'] for row in self.requests], [CREDENTIAL['api_key'], 'new-secret'])
        self.assertTrue(all(row['cookie'] is None for row in self.requests))
        self.assertNotIn('new-secret', json.dumps(self.requests[1]['body']))
        self.assertEqual(rotated['api_key'], 'new-secret')
        connector = transport._connector
        self.assertFalse(connector.closed)
        self.assertTrue(await transport.settle(timeout=5))
        self.assertTrue(connector.closed)
        for request in (1, 2):
            rows = [row for row in transport.timings if row['request'] == request]
            self.assertEqual(rows[0]['stage'], 'request_started')
            self.assertEqual(rows[-1]['stage'], 'stream_completed')
            self.assertIn('first_text_decoded', [row['stage'] for row in rows])
            self.assertEqual([row['stage'] for row in rows].count('first_text_queued'), 1)
            self.assertEqual([row['elapsed_seconds'] for row in rows],
                             sorted(row['elapsed_seconds'] for row in rows))
            self.assertTrue(all(set(row) == {'stage', 'request', 'at', 'elapsed_seconds'} for row in rows))
        self.assertIn('connection_completed', [r['stage'] for r in transport.timings if r['request'] == 1])
        self.assertIn('connection_reused', [r['stage'] for r in transport.timings if r['request'] == 2])
        for private in ('PRIVATE', 'new-secret', CREDENTIAL['api_key'], self.endpoint, 'provider-cookie'):
            self.assertNotIn(private, json.dumps(transport.timings))
        # Tracked child transports are included in parent settle() and stop_readers() so live child
        # readers and connectors cannot outlive worker shutdown.
        from .model_delegation import _child_transport
        child = _child_transport(transport)
        self.assertIsNot(child, transport)
        await self.consume(child)
        child_connector = child._connector
        self.assertFalse(child_connector.closed)
        gate_event = asyncio.Event()
        live_reader = asyncio.create_task(gate_event.wait())
        child._readers.add(live_reader)
        try:
            self.assertFalse(await transport.settle(timeout=0.05))
            self.assertFalse(live_reader.done())
            await transport.stop_readers()
            self.assertTrue(live_reader.done())
            self.assertTrue(child_connector.closed)
            self.assertTrue(await transport.settle(timeout=0.05))
        finally:
            if not live_reader.done():
                live_reader.cancel()
                await asyncio.gather(live_reader, return_exceptions=True)

    async def test_separate_transports_do_not_share_connections(self):
        first, second = self.transport(), self.transport()
        await self.consume(first)
        await self.consume(second)
        self.assertIsNot(self.connections[0], self.connections[1])
        # Settlement is repeatable and a later request gets a fresh pool.
        connector = first._connector
        self.assertTrue(await first.settle(timeout=5))
        self.assertTrue(await first.settle(timeout=5))
        await self.consume(first)
        self.assertTrue(connector.closed)
        self.assertIsNot(self.connections[0], self.connections[2])

    async def test_default_batching_delivers_first_text_while_provider_is_held(self):
        self.hold = True
        transport = AnthropicTransport(endpoint=self.endpoint)
        self.transports.append(transport)
        # The stream observer (local_model.StreamObserver) hears the start, and the provider's end only once it came.
        seen = []
        transport.stream_observer = SimpleNamespace(stream_started=lambda: seen.append('started'),
                                                    stream_confirmed=lambda: seen.append('confirmed'))
        events = transport.events(self.payload, CREDENTIAL)
        try:
            event = await asyncio.wait_for(anext(events), timeout=2)
            self.assertEqual(event['delta'], 'ok')
            self.assertFalse(self.release.is_set())
            self.assertEqual(seen, ['started'])
            self.assertEqual([row['stage'] for row in transport.timings].count('first_text_queued'), 1)
        finally:
            self.release.set()
        rest = [event async for event in events]
        self.assertEqual(rest[-1]['type'], 'response.completed')
        self.assertTrue(await transport.settle(timeout=5))
        self.assertEqual(seen, ['started', 'confirmed'])

    async def test_early_consumer_exit_still_drains_before_pool_closes(self):
        self.hold = True
        transport = self.transport()
        events = transport.events(self.payload, CREDENTIAL)
        self.assertEqual((await anext(events))['type'], 'response.output_text.delta')
        await events.aclose()
        connector = transport._connector
        self.assertFalse(await transport.settle(timeout=.001))
        self.assertFalse(connector.closed)
        self.release.set()
        self.assertTrue(await transport.settle(timeout=5))
        self.assertTrue(connector.closed)
        self.assertEqual(transport.timings[-1]['stage'], 'stream_completed')
        self.assertEqual(len(self.requests), 1)

    async def test_failed_response_is_not_retried_or_reported_as_completed(self):
        self.status = 503
        transport = self.transport()
        with self.assertRaises(AnthropicStreamSelectionDenied):
            await self.consume(transport)
        self.assertTrue(await transport.settle(timeout=5))
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(transport.timings[-1]['stage'], 'stream_failed')
        self.assertNotIn('first_text_decoded', [row['stage'] for row in transport.timings])
        self.assertNotIn('first_text_queued', [row['stage'] for row in transport.timings])
        self.assertNotIn('PRIVATE', json.dumps(transport.timings))

    async def test_disconnect_on_reused_socket_does_not_replay_post(self):
        import aiohttp
        transport = self.transport()
        await self.consume(transport)
        self.abort = True
        with self.assertRaises(aiohttp.ServerDisconnectedError) as caught:
            await self.consume(transport)
        self.assertTrue(await transport.settle(timeout=5))
        self.assertEqual(len(self.requests), 2)
        self.assertIs(self.connections[0], self.connections[1])
        rows = [row['stage'] for row in transport.timings if row['request'] == 2]
        self.assertIn('connection_reused', rows)
        self.assertEqual(rows[-1], 'stream_failed')
        # The break names its error, the reused socket, its idle time and how far the stream got.
        found = caught.exception.stream_break
        self.assertEqual({key: found[key] for key in ('error', 'reused', 'bytes', 'stream_seconds', 'model')},
                         {'error': 'ServerDisconnectedError', 'reused': True, 'bytes': 0, 'stream_seconds': None,
                          'model': transport.profile.model})
        self.assertGreaterEqual(found['idle_seconds'], 0)

    async def test_tool_only_stream_has_no_first_text_and_timing_storage_is_bounded(self):
        self.body = stream()  # No answer text is decoded.
        transport = self.transport()
        await self.consume(transport)
        self.assertNotIn('first_text_decoded', [row['stage'] for row in transport.timings])
        self.assertNotIn('first_text_queued', [row['stage'] for row in transport.timings])
        self.assertEqual(transport.timings[-1]['stage'], 'stream_completed')
        import time
        for _ in range(600):
            transport._mark('request_started', 1, time.monotonic())
        self.assertEqual(len(transport.timings), 512)
