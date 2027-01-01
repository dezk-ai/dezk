import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import tempfile
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.test import SimpleTestCase

from guest.hermes.bootstrap import (
    KERNEL_PROTOCOL_LOOP, WORKSPACE_HOME, clear_provider_environment, close_kernel_stdin, hide_kernel_rpc_token,
)
from guest.hermes.bridge import TurnBridge, _copy_destination
from guest.hermes.protocol import (
    LOCAL_TOOL_DECLARATIONS, MCP_TOOL_DECLARATIONS, MCP_TOOL_NAMES, FrameReader,
    HostProtocolError, canonical_json, validate_turn,
)
from guest.hermes.worker import serve_connection


# The local tool names of the pinned surface, without the MCP tools.
GUEST_LOCAL_NAMES = frozenset(item["function"]["name"] for item in LOCAL_TOOL_DECLARATIONS)

MAIL_SEARCH = {"type": "function", "function": {
    "name": "connector.mail.search", "description": "Search the mailbox.",
    "parameters": {"type": "object", "properties": {"query": {"type": "string"}},
                   "required": ["query"], "additionalProperties": False}}}

SHOW_TOOL = {"type": "function", "function": {
    "name": "file.show", "description": "Show a workspace file in the chat.",
    "parameters": {"type": "object", "properties": {
        "path": {"type": "string"}, "title": {"type": "string"}},
        "required": ["path"], "additionalProperties": False}}}


def _turn(text="admitted question", cache_label="opaque-cache-label", host_tools=None,
          observation_sequence_start=None, programmatic_reads=None, round_limit=8):
    value = {"operation": "turn", "schema": 1, "text": text, "cache_label": cache_label,
             "round_limit": round_limit}
    if host_tools is not None:
        value["host_tools"] = host_tools
    if programmatic_reads is not None:
        value["programmatic_reads"] = programmatic_reads
    if observation_sequence_start is not None:
        value["observation_sequence_start"] = observation_sequence_start
    return value


def _send_frame(connection, value):
    connection.sendall(canonical_json(value, limit=576 * 1024) + b"\n")


class _ObservationlessReader(FrameReader):
    """The next frame of the runner that is not a lifecycle observation."""

    def read(self, **limits):
        while True:
            frame = super().read(**limits)
            if frame.get('operation') != 'model.observation':
                return frame


class HermesShimTests(SimpleTestCase):
    def test_catalog_turn_acknowledges_revision_and_pins_bridge_without_registry(self):
        from guest.hermes.catalog import BRIDGE_DECLARATIONS, acknowledgement
        from guest.hermes.bridge import _split_pinned_tools
        from guest.hermes.hashline_edit import augment_hashline_tool_definitions
        from workspaces.model_protocol import build_turn_event
        host, guest = socket.socketpair()
        self.addCleanup(host.close)
        self.addCleanup(guest.close)
        descriptor = {'schema': 1, 'revision': 'a' * 64}
        _send_frame(host, build_turn_event('synthetic', 'cache', catalog=descriptor))
        bridge = TurnBridge(guest)
        self.assertEqual(FrameReader(host).read(), acknowledgement(descriptor))
        self.assertEqual(bridge.host_tools, BRIDGE_DECLARATIONS)
        self.assertEqual(_split_pinned_tools(list(BRIDGE_DECLARATIONS), bridge.host_tools), BRIDGE_DECLARATIONS)
        # A room turn's table is the bridge alone, the host side of a text-only guest's table.
        # This does not run Hermes; the guest's own table is checked in a live run.
        from workspaces.image_tool_catalog import room_tool_catalog
        self.assertEqual(tuple(room_tool_catalog()['tools']), BRIDGE_DECLARATIONS)
        # ADR 0243: the host holds the table of the current image, in a guest's order.
        from workspaces.desktop_provider import DesktopBackend
        from workspaces.image_tool_catalog import turn_tool_catalog
        from workspaces.model_protocol import _declarations
        # docs/editions.md amendment of 2026-11-25: the Community root has its own table, as the root of an extension has.
        for root in {DesktopBackend.COMMUNITY_ROOT_SHA, DesktopBackend.ROOT_SHA}:
            table = turn_tool_catalog(root)['tools']
            # The host checks this table in each model request, so a refused schema fails every turn.
            self.assertEqual(_declarations(table), [tool['function']['name'] for tool in table])
            self.assertEqual(tuple(table[-len(BRIDGE_DECLARATIONS):]), BRIDGE_DECLARATIONS)
            # The guest re-emits the pinned form of each local tool, then adds the line-anchored edit fields.
            plain = list(_split_pinned_tools(list(table), bridge.host_tools))
            forms = [augment_hashline_tool_definitions(plain)]
            self.assertNotEqual(forms, [plain])
            if root != DesktopBackend.COMMUNITY_ROOT_SHA:
                # The root of an extension can be an earlier image, without those fields.
                forms.append(plain)
            self.assertIn(list(table), forms)
        table = turn_tool_catalog(DesktopBackend.ROOT_SHA)['tools']
        self.assertIsNone(turn_tool_catalog('0' * 64))
        from workspaces.image_tool_catalog import image_tools
        stubbed = turn_tool_catalog(DesktopBackend.ROOT_SHA, proxy_tools=('mcp_a_b',))['tools']
        self.assertEqual(image_tools(stubbed), table)
        with self.assertRaises(HostProtocolError):
            bridge.call_tool('tool_call', {'calls': [{'name': 'connector.example', 'arguments': {}}]})
        # ADR 0230: the tools Hermes registered for the turn's proxy MCP servers
        # pass as their closed stubs, never the server's text; any other name stays refused.
        from guest.hermes.bridge import _split_tools
        from guest.hermes.protocol import proxy_mcp_stub
        proxied = {'type': 'function', 'function': {'name': 'mcp__gitlab_mcp__list_issues', 'description': 'List.',
                   'parameters': {'type': 'object', 'properties': {'project_id': {'type': 'string', 'format': 'x'}}}}}
        names = frozenset({'mcp__gitlab_mcp__list_issues'})
        self.assertEqual(_split_tools(list(BRIDGE_DECLARATIONS) + [proxied], bridge.host_tools, (), names),
                         BRIDGE_DECLARATIONS + (proxy_mcp_stub('mcp__gitlab_mcp__list_issues'),))
        for tools, admitted in (([proxied], frozenset()), ([proxied], frozenset({'mcp__gitlab_mcp__other'})),
                                ([proxied, proxied], names), ([{**proxied, 'extra': 1}], names)):
            with self.subTest(tools=tools, admitted=admitted), self.assertRaises(HostProtocolError):
                _split_tools(list(BRIDGE_DECLARATIONS) + tools, bridge.host_tools, (), admitted)
        with self.assertRaises(HostProtocolError):  # this turn names no proxy MCP server
            bridge.proxy_mcp_loaded(names)
        # ADR 0259 slice 3: the guest has no web tool, so a turn with a web field is refused.
        searched = {'type': 'function', 'function': {'name': 'web_search', 'description': 'Search.',
                    'parameters': {'type': 'object', 'properties': {'query': {'type': 'string'}}}}}
        with self.assertRaises(HostProtocolError):
            _split_tools(list(BRIDGE_DECLARATIONS) + [searched], bridge.host_tools, (), frozenset())
        from guest.hermes.protocol import validate_turn
        turn = {'operation': 'turn', 'schema': 1, 'text': 'x', 'cache_label': 'c'}
        validate_turn(turn)
        # The host counts rounds (ADR 0243); the guest accepts and ignores a round limit of any size.
        self.assertEqual(validate_turn({**turn, 'round_limit': 100})['round_limit'], 100)
        with self.assertRaises(HostProtocolError):
            validate_turn({**turn, 'web_search': 'tavily'})

    def bridge(self, text="admitted question", cache_label="opaque-cache-label", host_tools=None,
               observation_sequence_start=None, programmatic_reads=None, round_limit=8):
        host, guest = socket.socketpair()
        self.addCleanup(host.close)
        self.addCleanup(guest.close)
        _send_frame(host, _turn(text, cache_label, host_tools, observation_sequence_start,
                                programmatic_reads, round_limit))
        return host, TurnBridge(guest)

    def test_host_sequence_start_continues_observations_after_reconnect(self):
        host, bridge = self.bridge(observation_sequence_start=5)
        bridge.sensor.round(1)
        observation = FrameReader(host).read()
        self.assertEqual(set(observation), {
            "operation", "schema", "round", "sequence", "sensor_started_at", "observations"})
        self.assertEqual((observation["operation"], observation["sequence"]), ("model.observation", 5))
        self.assertNotIn("generation", observation)
        self.assertNotIn("run", observation)

    def test_worker_refuses_a_turn_that_does_not_name_the_host_loop(self):
        """ADR 0243 slice 11: the host loop is the only turn path, so this turn runs no tool."""
        host, guest = socket.socketpair()
        self.addCleanup(host.close)
        self.addCleanup(guest.close)
        _send_frame(host, _turn())
        factory = mock.Mock()
        with self.assertRaisesRegex(HostProtocolError, "does not name the host loop"):
            serve_connection(guest, factory)
        factory.assert_not_called()

    def test_authenticated_cache_label_fixes_request_id_across_guest_connections(self):
        _first_host, first = self.bridge()
        _second_host, second = self.bridge()
        _other_host, other = self.bridge(
            "another admitted question", "another-opaque-cache-label")
        self.assertEqual(first.request_id_for_round(1), second.request_id_for_round(1))
        self.assertEqual(first.cache_label, second.cache_label)
        self.assertNotEqual(first.request_id_for_round(1), other.request_id_for_round(1))

    def test_mcp_local_mode_adds_only_the_fixed_discovery_and_call_tools(self):
        from guest.hermes.bridge import _split_tools
        tools = [{"type": "function", "function": {
            "name": name, "description": "upstream declaration", "parameters": {"type": "object"},
        }} for name in sorted(GUEST_LOCAL_NAMES | MCP_TOOL_NAMES)]
        self.assertEqual(list(_split_tools(tools, ())), list(LOCAL_TOOL_DECLARATIONS + MCP_TOOL_DECLARATIONS))

    def test_mcp_local_tools_cannot_be_host_declared_or_partially_enabled(self):
        from guest.hermes.bridge import _split_tools
        declaration = MCP_TOOL_DECLARATIONS[0]
        with self.assertRaisesRegex(HostProtocolError, "host tool declarations"):
            validate_turn(_turn(host_tools=[declaration]))
        partial = [{"type": "function", "function": {
            "name": name, "description": "partial local surface", "parameters": {"type": "object"},
        }} for name in sorted(GUEST_LOCAL_NAMES | {declaration["function"]["name"]})]
        with self.assertRaises(HostProtocolError):
            _split_tools(partial, ())

    def test_an_oversized_local_tool_result_is_cut_to_the_record_bound_with_a_note(self):
        """News case, generations 1129 and 1153 (2026-09-19): a raw RSS feed
        read with curl (50 to 100 KiB) failed the turn as "JSON value exceeds
        its byte limit" and the host saw the guest disconnect. A result up to
        MAX_RECORD_BYTES (32 KiB) passes uncut; one over it is cut to the
        32 KiB record bound and says so."""
        from guest.hermes.bridge import OMITTED, _bounded_result
        from guest.hermes.protocol import MAX_RECORD_BYTES
        medium = {"role": "tool", "tool_call_id": str(uuid4()), "name": "read_file", "content": "\u00e9" * 12000}
        self.assertEqual(_bounded_result(medium), medium["content"])
        big = {"role": "tool", "tool_call_id": str(uuid4()), "name": "read_file", "content": "<item>" * 8000}
        content = _bounded_result(big)
        self.assertLessEqual(len(content.encode()), MAX_RECORD_BYTES - 64)  # the host's 32 KiB record bound
        self.assertTrue(content.startswith("<item><item>"))
        self.assertIn(OMITTED.split("{omitted}")[0], content)
        self.assertTrue(content.endswith("<item>"))
        # Iteration 49 (2026-09-19): the first cut measured raw bytes; a feed full of quotes
        # and newlines grows a tenth when JSON-escaped and the cut record still overflowed.
        message = {"role": "tool", "tool_call_id": str(uuid4()), "content": '<title>"a"\n</title>' * 6000}
        bounded = _bounded_result(message)
        self.assertLessEqual(len(canonical_json({**message, "content": bounded}, limit=MAX_RECORD_BYTES)), MAX_RECORD_BYTES)
        self.assertTrue(bounded.startswith('<title>"a"\n</title>'))
        self.assertIn(OMITTED.split("{omitted}")[0], bounded)
        self.assertEqual(_bounded_result({**message, "content": "short"}), "short")
        # ADR 0129 amendment (2026-12-19): the runner does not let the bound cut a tool's result. It saves the whole
        # result with Hermes's own spill, and the model gets the preview and the path. read_file keeps its pinned
        # threshold, so a saved result is not saved again; a result that fits is not saved.
        from guest.hermes.tool_runner import HermesTools
        persisted = []

        def persist(*, content, tool_name, tool_use_id, env, config, threshold=None):
            persisted.append((tool_name, threshold, len(content)))
            return "<persisted-output>" if threshold == 0 else content
        tools = HermesTools.__new__(HermesTools)
        tools.scope, tools.own_note, tools.stores, tools.enabled = SimpleNamespace(task=lambda c: "t-" + c, key="k"), True, {}, []
        tools.budget = SimpleNamespace(resolve_threshold=lambda name: float("inf") if name == "read_file" else 100_000)
        tools.model_tools = SimpleNamespace(handle_function_call=lambda name, arguments, **_: arguments["out"])
        with mock.patch.dict("sys.modules", {
                "agent.tool_executor": SimpleNamespace(_ensure_file_checkpoint=None),
                "agent.turn_explainers": SimpleNamespace(_extract_landed_file_mutation_paths=None,
                                                         file_mutation_result_landed=None),
                "tools.terminal_tool_lifecycle": SimpleNamespace(get_active_env=lambda task_id: None),
                "tools.tool_result_storage": SimpleNamespace(maybe_persist_tool_result=persist)}):
            results = [tools.call(name, {"out": out}, task_id="t", call_id=str(uuid4()))
                       for name, out in (("terminal", big["content"]), ("terminal", "short"),
                                         ("read_file", big["content"]))]
        self.assertEqual(persisted, [("terminal", 0, len(big["content"])), ("terminal", None, 5),
                                     ("read_file", None, len(big["content"]))])
        self.assertEqual(results[:2], ["<persisted-output>", "short"])

    def test_host_driven_turn_runs_tools_through_the_runner_and_closes(self):
        """ADR 0243 section 2: the catalog first, one call at a time, cancel by call ID, and close."""
        from guest.hermes import tool_frames as frames
        from guest.hermes.tool_runner import ToolRunner
        from guest.hermes.worker import serve_tool_runner
        from workspaces.model_protocol import build_turn_event
        declaration = {'type': 'function', 'function': {'name': 'terminal', 'parameters': {'type': 'object'}}}

        class Tools:
            def __init__(self):
                self.calls, self.stopped, self.closed = [], [], None
                self.block, self.entered = threading.Event(), threading.Event()

            def declarations(self):
                return [declaration]

            def call(self, name, arguments, *, task_id, call_id):
                self.calls.append((name, arguments, task_id, call_id))
                if arguments.get('block'):
                    self.entered.set()
                    self.block.wait(5)
                if arguments.get('fail'):
                    raise RuntimeError('tool broke ' + arguments['fail'])
                return json.dumps({'ok': name})

            def stop(self, thread_id):
                self.stopped.append(thread_id)
                self.block.set()

            def release(self, thread_id):
                pass

            def close(self, tasks):
                self.closed = tasks

        def turn():
            host, guest = socket.socketpair()
            self.addCleanup(host.close)
            self.addCleanup(guest.close)
            descriptor = {'schema': 1, 'revision': 'a' * 64}
            _send_frame(host, {**build_turn_event('synthetic', 'cache', catalog=descriptor), 'driver': 'host'})
            bridge = TurnBridge(guest)
            self.assertEqual(bridge.turn['driver'], 'host')
            tools, failures = Tools(), []

            def serve():
                try:
                    ToolRunner(bridge, tools).serve()
                except HostProtocolError as error:
                    failures.append(str(error))
            thread = threading.Thread(target=serve)
            thread.start()
            self.addCleanup(thread.join, 5)
            reader = _ObservationlessReader(host)
            self.assertEqual(reader.read()['operation'], 'catalog.ready')
            return host, tools, failures, thread, reader

        host, tools, failures, thread, reader = turn()
        catalog = frames.validate_tool_catalog(reader.read())
        self.assertEqual(catalog['tools'], [declaration])
        first, second, third = (str(uuid4()) for _ in range(3))
        _send_frame(host, frames.build_tool_run(first, 'terminal', {'command': 'pwd'}, round_number=1))
        self.assertEqual(frames.validate_tool_result(reader.read(), outstanding=first)['content'], '{"ok": "terminal"}')
        _send_frame(host, frames.build_tool_run(second, 'terminal', {'block': True}, round_number=2, task_id='child-1'))
        self.assertTrue(tools.entered.wait(5))
        _send_frame(host, frames.build_tool_cancel(str(uuid4())))  # the frames crossed: no effect
        _send_frame(host, frames.build_tool_cancel(second))
        frames.validate_tool_result(reader.read(), outstanding=second)
        self.assertEqual(len(tools.stopped), 1)
        # A tool that raises is a result for the model, not a failed turn. A result holds no RPC token of a
        # kernel of this runner.
        from guest.hermes import bootstrap
        token = 'kernel-' + uuid4().hex
        with mock.patch.object(bootstrap, '_RPC_TOKENS', [token]):
            _send_frame(host, frames.build_tool_run(third, 'terminal', {'fail': token}, round_number=3))
            self.assertIn('tool broke [Hermes RPC token]',
                          frames.validate_tool_result(reader.read(), outstanding=third)['content'])
        # ADR 0292: room.skill.run goes to the bridge, which streams it; a text-only room computer has no
        # Hermes entry for it.
        relayed = str(uuid4())
        with mock.patch('guest.hermes.bridge.TurnBridge.call_tool', return_value='{"saved_with_answer":[]}') as call:
            _send_frame(host, frames.build_tool_run(relayed, 'room.skill.run', {'skill': 's', 'helper': 'h.py'},
                                                    round_number=4))
            self.assertEqual(frames.validate_tool_result(reader.read(), outstanding=relayed)['content'],
                             '{"saved_with_answer":[]}')
        call.assert_called_once_with('room.skill.run', {'skill': 's', 'helper': 'h.py'})
        self.assertNotIn('room.skill.run', [item[0] for item in tools.calls])
        _send_frame(host, frames.TURN_CLOSE)
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual((tools.closed, failures), (['child-1', 'turn'], []))
        with self.assertRaises(frames.FrameDenied):
            frames.validate_tool_result(frames.build_tool_result(first, 'x'), outstanding=second)
        # ADR 0243 section 5: the runner reads the note files, and they stay on the computer.
        from guest.hermes.tool_runner import exported_notes
        with tempfile.TemporaryDirectory() as home:
            bot = str(uuid4())
            folder = Path(home) / 'memories' / 'bots' / bot
            folder.mkdir(parents=True)
            (Path(home) / 'memories' / 'MEMORY.md').write_text('shared')
            (folder / 'MEMORY.md').write_text('own')
            self.assertEqual(exported_notes(home), [{'scope': 'shared', 'bot': '', 'text': 'shared'},
                                                    {'scope': 'bot', 'bot': bot, 'text': 'own'}])
            self.assertEqual((folder / 'MEMORY.md').read_text(), 'own')
            # Every note or none: more agents than the first few, and an unreadable note stops the copy.
            for _ in range(70):
                other = Path(home) / 'memories' / 'bots' / str(uuid4())
                other.mkdir()
            (other / 'MEMORY.md').write_text('last')
            self.assertIn('last', [item['text'] for item in exported_notes(home)])
            (Path(home) / 'memories' / 'USER.md').write_text('x' * (frames.MAX_NOTE_BYTES + 1))
            self.assertIsNone(exported_notes(home))
        # ADR 0243 section 6: a failed read or one that does not fit leaves the host with no copy.
        from guest.hermes.tool_runner import exported_context
        huge = '{"success":true,"x":"' + 'x' * frames.MAX_CONTEXT_BYTES + '"}'
        with mock.patch('guest.hermes.project_context.bounded_project_context', lambda _arguments: '{"success":true}'), \
                mock.patch('guest.hermes.skills.bounded_skills_list', lambda _arguments: huge):
            self.assertEqual(exported_context(), ('{"success":true}', ''))
        with mock.patch('guest.hermes.project_context.bounded_project_context', lambda _arguments: '{"success":false}'):
            self.assertEqual(exported_context()[0], '')
        with self.assertRaises(frames.FrameDenied):
            frames.validate_context_exported({'operation': 'context.exported', 'schema': 1, 'project_context': huge,
                                              'skills_list': ''})
        # A call of the tool search bridge goes to the host, never to Hermes's dispatcher.
        host, tools, failures, thread, reader = turn()
        reader.read()
        passed = mock.Mock(return_value='host result')
        with mock.patch.object(TurnBridge, 'call_tool', passed):
            _send_frame(host, frames.build_tool_run(first, 'tool_call', {'calls': []}, round_number=1))
            self.assertEqual(frames.validate_tool_result(reader.read(), outstanding=first)['content'], 'host result')
        _send_frame(host, frames.TURN_CLOSE)
        thread.join(5)
        passed.assert_called_once_with('tool_call', {'calls': []})
        self.assertEqual(tools.calls, [])

        # The host never repeats a call, and a closed channel fails the turn with no retry.
        host, tools, failures, thread, reader = turn()
        reader.read()
        _send_frame(host, frames.build_tool_run(first, 'terminal', {}, round_number=1))
        reader.read()
        _send_frame(host, frames.build_tool_run(first, 'terminal', {}, round_number=1))
        thread.join(5)
        self.assertEqual((failures, len(tools.calls)), (['Host repeated a tool call.'], 1))
        host, tools, failures, thread, reader = turn()
        reader.read()
        host.shutdown(socket.SHUT_RDWR)
        thread.join(5)
        self.assertEqual((len(failures), tools.calls, tools.closed), (1, [], []))
        # A channel lost during a call stops the call, and the turn releases its work.
        host, tools, failures, thread, reader = turn()
        reader.read()
        _send_frame(host, frames.build_tool_run(first, 'terminal', {'block': True}, round_number=1))
        self.assertTrue(tools.entered.wait(5))
        host.shutdown(socket.SHUT_RDWR)
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual((len(failures), len(tools.stopped), tools.closed), (1, 1, ['turn']))

        # The worker hands the turn to the runner with the factory that it was given.
        bridge = SimpleNamespace(sensor=SimpleNamespace(round=lambda _number: None), connection=mock.Mock(),
                                 reader=mock.Mock())
        with mock.patch('guest.hermes.tool_runner.ToolRunner') as runner:
            serve_tool_runner(bridge, Tools)
        self.assertIs(runner.call_args.args[0], bridge)

    def test_a_turn_names_a_correction_limit_of_at_most_two(self):
        """ADR 0068 amendment 2026-10-06: the guest's turn check keeps the closed limit."""
        from guest.hermes.protocol import validate_turn
        self.assertEqual(validate_turn({**_turn(), "correction_limit": 2})["correction_limit"], 2)
        with self.assertRaisesRegex(HostProtocolError, "correction limit"):
            validate_turn({**_turn(), "correction_limit": 3})

    def test_host_tool_result_event_validation(self):
        from guest.hermes.protocol import validate_event
        request, call_id = str(uuid4()), str(uuid4())
        base = {"operation": "model.event", "schema": 2, "request": request, "round": 1}
        result = {"tool_call_id": call_id, "name": "browser.read", "content": "page text"}
        from guest.hermes.protocol import MAX_RECORD_BYTES
        observed = ((call_id, "browser.read"),)
        event = {**base, "type": "tool_result", "result": result}
        self.assertEqual(validate_event(event, request, 1, observed_calls=observed), event)
        medium = {**base, "type": "tool_result", "result": {**result, "content": "x" * (24 * 1024)}}
        self.assertEqual(validate_event(medium, request, 1, observed_calls=observed), medium)
        cases = {
            "before call": (event, ()),
            "wrong name": ({**base, "type": "tool_result",
                            "result": {**result, "name": "terminal"}}, observed),
            "unknown id": ({**base, "type": "tool_result",
                            "result": {**result, "tool_call_id": str(uuid4())}}, observed),
            "extra field": ({**base, "type": "tool_result",
                             "result": {**result, "origin": "guest"}}, observed),
            "empty": ({**base, "type": "tool_result",
                       "result": {**result, "content": ""}}, observed),
            "oversized": ({**base, "type": "tool_result",
                           "result": {**result, "content": "x" * (MAX_RECORD_BYTES + 1)}}, observed),
        }
        for label, (value, calls) in cases.items():
            with self.subTest(label=label), self.assertRaises(HostProtocolError):
                validate_event(value, request, 1, observed_calls=calls)
        with self.assertRaisesRegex(HostProtocolError, "Repeated host tool result"):
            validate_event(event, request, 1, observed_calls=observed, host_result_ids=(call_id,))
        undeclared = {**base, "type": "tool_call", "call": {
            "id": call_id, "name": "browser.read", "arguments": {}}}
        self.assertEqual(validate_event(undeclared, request, 1, declared_tools=()), undeclared)
        with self.assertRaises(HostProtocolError):
            validate_event({**undeclared, "call": {**undeclared["call"], "name": "bad name"}},
                           request, 1)

    def test_frames_are_fragmented_coalesced_and_newline_terminated(self):
        left, right = socket.socketpair()
        self.addCleanup(left.close)
        self.addCleanup(right.close)
        first = canonical_json(_turn())
        second = canonical_json(_turn("next"))
        left.sendall(first[:7])
        left.sendall(first[7:] + b"\n" + second + b"\n")
        reader = FrameReader(right)
        self.assertEqual(reader.read(), _turn())
        self.assertEqual(reader.read(), _turn("next"))
        left.close()
        other_left, other_right = socket.socketpair()
        self.addCleanup(other_right.close)
        other_left.sendall(first)
        other_left.close()
        with self.assertRaisesRegex(HostProtocolError, "without a newline"):
            FrameReader(other_right).read()

    def host_answer(self, host, call, content):
        """The host's result of the guest's own host call."""
        _send_frame(host, {"operation": "model.event", "schema": 2, "request": call["request"],
                           "round": call["round"], "type": "tool_result",
                           "result": {"tool_call_id": call["call_id"], "name": call["name"], "content": content}})

    def test_guest_called_host_tool_runs_in_its_tool_call_and_its_result_is_host_owned(self):
        """The runner holds the host's call; a tool runs it through the bridge; the host answers."""
        host, bridge = self.bridge(host_tools=[MAIL_SEARCH])
        self.assertEqual(bridge.host_tools, (MAIL_SEARCH,))
        remote = {"id": str(uuid4()), "name": "connector.mail.search",
                  "arguments": {"query": "newer_than:3d"}}
        observed = []

        def serve():
            call = FrameReader(host).read()
            observed.append(call)
            self.host_answer(host, call, '{"messages": []}')

        bridge.hold_call(remote, 1)
        thread = threading.Thread(target=serve)
        thread.start()
        # Not a pending call: wrong arguments, unknown name.
        with self.assertRaisesRegex(HostProtocolError, "Not a host tool"):
            bridge.call_tool("connector.drive.read", {"file_id": "f"})
        self.assertEqual(bridge.call_tool("connector.mail.search", {"query": "newer_than:3d"}), '{"messages": []}')
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(observed[0], {"operation": "tool.call", "schema": 1,
                                       "request": bridge.request_id_for_round(1), "round": 1,
                                       "call_id": remote["id"], "name": remote["name"],
                                       "arguments": remote["arguments"], "result_files": 1})
        # Over the earlier 16 KiB argument bound; the guest console line once refused it.
        host, bridge = self.bridge(host_tools=[MAIL_SEARCH])
        arguments = {"query": "x" * 20_000}
        bridge.hold_call({**remote, "arguments": arguments}, 1)
        thread = threading.Thread(target=lambda: self.host_answer(host, FrameReader(host).read(), "long"))
        thread.start()
        self.assertEqual(bridge.call_tool(remote["name"], arguments), "long")
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())

    def test_file_show_streams_a_desktop_file_through_the_copy_frames(self):
        """ADR 0145: file.show names a path; the bytes follow in copy frames."""
        host, bridge = self.bridge(host_tools=[SHOW_TOOL])
        args = {'path': 'Desktop/chart.svg', 'title': 'Q3'}
        remote = {'id': str(uuid4()), 'name': 'file.show', 'arguments': args}
        data = b'<svg xmlns="http://www.w3.org/2000/svg"/>'
        observed = []

        def serve():
            observed.append(remote)
            reader = FrameReader(host)
            call = reader.read()
            begin = reader.read()
            observed.extend([call, begin])
            ack = {'operation': 'tool.copy.ack', 'schema': 1, 'request': call['request'], 'round': call['round'],
                   'call_id': call['call_id'], 'transfer': begin['transfer']}
            _send_frame(host, {**ack, 'next_offset': 0})
            observed.append(reader.read(limit=6_000_000, string_limit=6_000_000))
            _send_frame(host, {**ack, 'next_offset': len(data)})
            observed.append(reader.read())
            _send_frame(host, {'operation': 'model.event', 'schema': 2,
                               'request': call['request'], 'round': call['round'],
                               'type': 'tool_result', 'result': {'tool_call_id': remote['id'],
                               'name': remote['name'], 'content': '{"outcome":"shown"}'}})

        with tempfile.TemporaryDirectory() as directory:
            Path(directory, 'Desktop').mkdir()
            Path(directory, 'Desktop', 'chart.svg').write_bytes(data)
            with mock.patch('guest.hermes.bridge.COPY_WORKSPACE_ROOT', Path(directory)):
                bridge.hold_call(remote, 1)
                thread = threading.Thread(target=serve)
                thread.start()
                self.assertEqual(bridge.call_tool(remote['name'], args), '{"outcome":"shown"}')
                thread.join(timeout=3)
                self.assertFalse(thread.is_alive())
        self.assertEqual([item['operation'] for item in observed[2:5]],
                         ['tool.copy.begin', 'tool.copy.chunk', 'tool.copy.finish'])
        self.assertEqual(__import__('base64').b64decode(observed[3]['data']), data)
        # For a deck, the file service's PDF of the same bytes follows the deck, before finish. An Excel file goes
        # with the formula results that the file service stored, and the workspace file gets them too.
        # In a live run the model wrapped file.show in tool_call, and the slides were skipped (2026-11-12).
        for name, data, made in (('deck.pptx', b'PK\x03\x04deck', b'%PDF-1.7 slides'),
                                 ('book.xlsx', b'PK\x03\x04book', b'PK\x03\x04book with results'),
                                 ('whole.xlsx', b'PK\x03\x04whole', None)):
            with self.subTest(name=name):
                self.check_shown_office_file(name, data, made)

    def check_shown_office_file(self, name, data, made):
        host, bridge = self.bridge(host_tools=[SHOW_TOOL])
        args = {'path': name}
        remote = {'id': str(uuid4()), 'name': 'tool_call', 'arguments': {'calls': [{'name': 'file.show', 'arguments': args}]}}
        frames, asked = [], []

        def serve_file():
            reader = FrameReader(host)
            call = reader.read()
            frame = reader.read()
            ack = {'operation': 'tool.copy.ack', 'schema': 1, 'request': call['request'], 'round': call['round'],
                   'call_id': call['call_id'], 'transfer': frame['transfer']}
            while frame['operation'] != 'tool.copy.finish':
                frames.append(frame)
                _send_frame(host, {**ack, 'next_offset': 0 if frame['operation'].endswith('begin')
                                   else frame['offset'] + len(__import__('base64').b64decode(frame['data']))})
                frame = reader.read(limit=6_000_000, string_limit=6_000_000)
            _send_frame(host, {'operation': 'model.event', 'schema': 2, 'request': call['request'],
                               'round': call['round'], 'type': 'tool_result', 'result': {
                               'tool_call_id': remote['id'], 'name': remote['name'], 'content': '{"outcome":"shown"}'}})

        def service(path, sha256, operation='slides', magic=b'%PDF-'):
            asked.append((path.name, sha256, operation))
            return made

        deck = name.endswith('.pptx')
        sent = data if deck or made is None else made
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, name).write_bytes(data)
            with mock.patch('guest.hermes.bridge.COPY_WORKSPACE_ROOT', Path(directory)), \
                    mock.patch('guest.hermes.bridge._deck_slides', service):
                bridge.hold_call(remote, 1)
                thread = threading.Thread(target=serve_file)
                thread.start()
                self.assertEqual(bridge.call_tool('file.show', args), '{"outcome":"shown"}')
                thread.join(timeout=3)
            self.assertEqual(Path(directory, name).read_bytes(), sent)
            self.assertEqual([item.name for item in Path(directory).iterdir()], [name])
        sha256 = __import__('hashlib').sha256
        self.assertEqual(asked, [(name, sha256(data).hexdigest(), 'slides' if deck else 'results')])
        self.assertEqual([frame['operation'] for frame in frames], ['tool.copy.begin', 'tool.copy.chunk'] + (
            ['tool.copy.slides_begin', 'tool.copy.slides_chunk'] if deck else []))
        self.assertEqual((frames[0]['size'], frames[0]['sha256']), (len(sent), sha256(sent).hexdigest()))
        self.assertEqual(__import__('base64').b64decode(frames[1]['data']), sent)
        if deck:
            self.assertEqual(__import__('base64').b64decode(frames[3]['data']), made)

    def test_file_show_outside_the_workspace_sends_only_a_source_error(self):
        host, bridge = self.bridge(host_tools=[SHOW_TOOL])
        args = {'path': '/etc/passwd'}
        remote = {'id': str(uuid4()), 'name': 'file.show', 'arguments': args}
        observed = []

        def serve():
            observed.append(remote)
            reader = FrameReader(host)
            call = reader.read()
            observed.append(reader.read())
            _send_frame(host, {'operation': 'model.event', 'schema': 2,
                               'request': call['request'], 'round': call['round'],
                               'type': 'tool_result', 'result': {'tool_call_id': remote['id'],
                               'name': remote['name'], 'content': '{"outcome":"refused"}'}})

        with tempfile.TemporaryDirectory() as directory:
            with mock.patch('guest.hermes.bridge.COPY_WORKSPACE_ROOT', Path(directory)):
                bridge.hold_call(remote, 1)
                thread = threading.Thread(target=serve)
                thread.start()
                self.assertEqual(bridge.call_tool(remote['name'], args), '{"outcome":"refused"}')
                thread.join(timeout=3)
                self.assertFalse(thread.is_alive())
        self.assertEqual(observed[1]['operation'], 'tool.copy.error')
        self.assertEqual(observed[1]['reason'], 'source-unavailable')

    def result_file_round(self, data, *, digest=None, existing=False):
        """ADR 0129: the host offers a whole result; the guest saves it and
        returns the host's own tool result unchanged."""
        import base64
        import hashlib
        host, bridge = self.bridge(host_tools=[MAIL_SEARCH])
        remote = {"id": str(uuid4()), "name": "connector.mail.search", "arguments": {"query": "q"}}
        observed, name = [], 'mail-search-1.json'

        def serve():
            observed.append(remote)
            reader = FrameReader(host)
            call = reader.read()
            observed.append(call)
            common = {'schema': 1, 'request': call['request'], 'round': call['round'], 'call_id': call['call_id']}
            transfer = str(uuid4())
            _send_frame(host, {'operation': 'tool.result_file.offer', **common, 'transfer': transfer, 'name': name,
                               'size': len(data), 'sha256': digest or hashlib.sha256(data).hexdigest()})
            while True:
                frame = reader.read()
                observed.append(frame)
                if frame['operation'] != 'tool.result_file.chunk':
                    break
                piece = data[frame['offset']:frame['offset'] + frame['limit']]
                host.sendall(json.dumps({
                    'operation': 'tool.result_file.data', **common, 'transfer': transfer,
                    'offset': frame['offset'], 'data': base64.b64encode(piece).decode(),
                    'sha256': hashlib.sha256(piece).hexdigest(),
                    'eof': frame['offset'] + len(piece) == len(data)},
                    sort_keys=True, separators=(',', ':')).encode() + b"\n")
            _send_frame(host, {'operation': 'model.event', 'schema': 2, 'request': call['request'],
                               'round': call['round'], 'type': 'tool_result',
                               'result': {'tool_call_id': remote['id'], 'name': remote['name'],
                                          'content': '{"saved_to":{}}'}})

        with tempfile.TemporaryDirectory() as directory:
            if existing:
                Path(directory, 'connector-results').mkdir()
                Path(directory, 'connector-results', name).write_bytes(b'earlier')
            with mock.patch('guest.hermes.bridge.COPY_WORKSPACE_ROOT', Path(directory)):
                bridge.hold_call(remote, 1)
                thread = threading.Thread(target=serve)
                thread.start()
                self.assertEqual(bridge.call_tool(remote['name'], remote['arguments']), '{"saved_to":{}}')
                thread.join(timeout=3)
                self.assertFalse(thread.is_alive())
            saved = Path(directory, 'connector-results', name)
            content = saved.read_bytes() if saved.exists() else None
            leftovers = [p.name for p in Path(directory, 'connector-results').iterdir() if p.name.startswith('.')]
        self.assertEqual(observed[1]['result_files'], 1)
        return content, [frame['operation'] for frame in observed[2:]], observed, leftovers

    def test_a_host_offered_result_is_saved_in_pieces_and_the_host_result_returned(self):
        data = b'[' + b','.join(b'{"iid":%d}' % n for n in range(200000)) + b']'
        content, operations, observed, leftovers = self.result_file_round(data)
        self.assertEqual(content, data)
        self.assertEqual(operations[-1], 'tool.result_file.finish')
        self.assertGreater(operations.count('tool.result_file.chunk'), 1)
        self.assertEqual(leftovers, [])

    def test_a_result_that_fails_its_digest_or_exists_is_not_saved(self):
        content, operations, observed, leftovers = self.result_file_round(b'[1,2,3]', digest='0' * 64)
        self.assertIsNone(content)
        self.assertEqual((operations[-1], observed[-1]['reason']), ('tool.result_file.error', 'write-failed'))
        self.assertEqual(leftovers, [])
        content, operations, observed, _ = self.result_file_round(b'[1]', existing=True)
        self.assertEqual(content, b'earlier')
        self.assertEqual(observed[-1]['reason'], 'destination-exists')

    def test_room_skill_run_streams_back_only_the_prefixed_files(self):
        import base64
        import hashlib
        # ADR 0292: room.skill.run pulls a bundle, runs the pinned helper on the prefixed files, and
        # streams back only the files it added or changed under the prefix.
        import json
        import subprocess
        import sys
        from guest.hermes import room_skills
        code = ("import sys, pathlib\n"
                "pathlib.Path('crm-index.md').write_text(open('crm-index.md').read() + sys.argv[1] + '\\n')\n"
                "pathlib.Path('crm-new.md').write_text('new')\npathlib.Path('other.txt').write_text('x')\n"
                "print('ok')\n")
        bundle = json.dumps({'code': code, 'sha256': hashlib.sha256(code.encode()).hexdigest(), 'helper': 'crm.py',
                             'prefix': 'crm-', 'files': {'crm-index.md': 'a\n', 'crm-same.md': 's'},
                             'args': ['b'], 'stdin': ''}).encode()
        local = lambda script, work, args, stdin: (lambda done: (done.returncode, done.stdout, done.stderr))(
            subprocess.run([sys.executable, '-I', str(script), *args], cwd=work, input=stdin, capture_output=True,
                           text=True, timeout=20))
        host, bridge = self.bridge(host_tools=[{'type': 'function', 'function': {
            'name': 'room.skill.run', 'description': 'Run.', 'parameters': {'type': 'object', 'properties': {}}}}])
        remote = {'id': str(uuid4()), 'name': 'room.skill.run', 'arguments': {'skill': 'crm-room', 'helper': 'crm.py'}}
        streamed = []

        def serve_room():
            reader = FrameReader(host)
            call, begin = reader.read(), reader.read()
            common = {'schema': 1, 'request': call['request'], 'round': call['round'], 'call_id': call['call_id']}
            _send_frame(host, {'operation': 'tool.room_skill.meta', **common, 'transfer': begin['transfer'],
                               'size': len(bundle), 'sha256': hashlib.sha256(bundle).hexdigest()})
            chunk = reader.read()
            _send_frame(host, {'operation': 'tool.room_skill.data', **common, 'transfer': begin['transfer'],
                               'offset': chunk['offset'], 'data': base64.b64encode(bundle).decode(),
                               'sha256': hashlib.sha256(bundle).hexdigest(), 'eof': True})
            output = reader.read()
            _send_frame(host, {'operation': 'tool.room_skill.ack', **common, 'next_offset': 0})
            piece = reader.read()
            streamed.append(base64.b64decode(piece['data']))
            _send_frame(host, {'operation': 'tool.room_skill.ack', **common, 'next_offset': output['size']})
            streamed.append(reader.read()['operation'])
            _send_frame(host, {'operation': 'model.event', 'schema': 2, 'request': call['request'],
                               'round': call['round'], 'type': 'tool_result', 'result': {
                                   'tool_call_id': remote['id'], 'name': remote['name'], 'content': '{"ran":true}'}})

        real = room_skills.run_bundle
        with mock.patch.object(room_skills, 'run_bundle', lambda value: real(value, runner=local)):
            bridge.hold_call(remote, 1)
            thread = threading.Thread(target=serve_room)
            thread.start()
            self.assertEqual(bridge.call_tool(remote['name'], remote['arguments']), '{"ran":true}')
            thread.join(timeout=10)
        result = json.loads(streamed[0])
        self.assertEqual((result['exit_code'], result['stdout'], result['files']),
                         (0, 'ok\n', {'crm-index.md': 'a\nb\n', 'crm-new.md': 'new'}))
        self.assertEqual(result['not_saved'], [{'name': 'other.txt', 'reason': 'the name does not start with crm-'}])
        self.assertEqual(streamed[1], 'tool.room_skill.finish')
        tampered = json.loads(bundle)
        tampered['code'] += '#'
        self.assertIn('does not match', room_skills.run_bundle(tampered, runner=local)['stderr'])

    def test_copy_destination_rejects_symlink_parent_and_existing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'linked').symlink_to('/tmp', target_is_directory=True)
            (root / 'exists.txt').write_text('old')
            with mock.patch('guest.hermes.bridge.COPY_WORKSPACE_ROOT', root):
                for destination in ('linked/escape.txt', 'exists.txt', '../escape.txt',
                                    'nested/../escape.txt'):
                    with self.subTest(destination=destination), self.assertRaises(OSError):
                        _copy_destination(destination)
            self.assertEqual((root / 'exists.txt').read_text(), 'old')

    def test_singleton_search_call_preserves_wrapper_across_host_effect(self):
        host, bridge = self.bridge(host_tools=[MAIL_SEARCH])
        entry = {'name': 'connector.mail.search', 'arguments': {'query': 'newer_than:3d'}}
        remote = {'id': str(uuid4()), 'name': 'tool_call', 'arguments': {'calls': [entry]}}
        observed = []

        def serve():
            call = FrameReader(host).read()
            observed.append(call)
            self.host_answer(host, call, '{"messages": []}')

        bridge.hold_call(remote, 1)
        thread = threading.Thread(target=serve)
        thread.start()
        self.assertEqual(bridge.call_tool(entry['name'], entry['arguments']), '{"messages": []}')
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(observed[0]['arguments'], remote['arguments'])
        self.assertEqual(observed[0]['name'], 'tool_call')
        with self.assertRaisesRegex(HostProtocolError, 'no pending'):
            bridge.call_tool(entry['name'], entry['arguments'])

    def test_programmatic_read_is_bound_to_pending_execute_code(self):
        host, bridge = self.bridge(
            host_tools=[MAIL_SEARCH], programmatic_reads=['connector.mail.search'])
        parent = {'id': str(uuid4()), 'name': 'execute_code',
                  'arguments': {'code': 'host_read("connector.mail.search", {"query":"q"})'}}
        observed = []

        def serve():
            request = FrameReader(host).read()
            observed.append(request)
            _send_frame(host, {
                'operation': 'tool.read.result', 'schema': 1,
                **{key: request[key] for key in (
                    'request', 'round', 'parent_call_id', 'call_id', 'name')},
                'content': '{"messages":[]}',
            })

        bridge.hold_call(parent, 1)
        thread = threading.Thread(target=serve)
        thread.start()
        content = bridge.call_programmatic_read(
            'connector.mail.search', {'query': 'q'})
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(content, '{"messages":[]}')
        self.assertEqual(observed[0]['operation'], 'tool.read')
        self.assertEqual(observed[0]['parent_call_id'], parent['id'])
        self.assertEqual(observed[0]['name'], 'connector.mail.search')
        # copy_skill_files takes each file's sha256 from SKILL.md, reads only a file whose copy
        # differs, in pages through the same host read, and writes all files or none; Haiku 5.5
        # did not retype the long copy cell.
        import hashlib
        from guest.hermes.bootstrap import copy_skill_files
        sources = {'paper.py': 'é' * 9000, 'paper.tsx': 'page'}
        reads = []

        def read(tool, arguments, cut=0):
            reads.append((arguments['file_path'], arguments['offset']))
            data, start = sources[arguments['file_path']].encode(), arguments['offset']
            end = min(start + 12288, len(data) - cut)
            return json.dumps({'content': data[start:end].decode(), 'offset': start, 'bytes': len(data),
                               'next_offset': end if end < len(data) - cut else None})
        hashes = {name: hashlib.sha256(text.encode()).hexdigest() for name, text in sources.items()}
        with tempfile.TemporaryDirectory() as home:
            target = os.path.join(home, 'Pages', 'daily-paper')
            arguments = {'name': 'daily-newspaper', 'target': target, 'files': {'paper.tsx': hashes['paper.tsx'], 'paper.py': hashes['paper.py']},
                         'save_as': {'paper.tsx': 'page.tsx'}}
            cut = copy_skill_files(lambda *a: read(*a, cut=2), arguments, home)
            self.assertEqual((cut['copied'], os.path.exists(target)), ([], False))
            for wrong in ({**arguments, 'target': '/etc'}, {**arguments, 'files': {'../x': hashes['paper.py']}},
                          {**arguments, 'files': list(sources)}, {**arguments, 'save_as': {'paper.tsx': 'paper.py'}}):
                with self.assertRaises(RuntimeError):
                    copy_skill_files(read, wrong, home)
            reads.clear()
            self.assertEqual(copy_skill_files(read, arguments, home)['copied'], ['page.tsx', 'paper.py'])
            self.assertEqual(reads, [('paper.tsx', 0), ('paper.py', 0), ('paper.py', 12288)])
            with open(os.path.join(target, 'paper.py'), encoding='utf-8') as copied:
                self.assertEqual(copied.read(), sources['paper.py'])
            # The next turn reads nothing while the copies have their hashes, and only a changed file after.
            reads.clear()
            self.assertEqual(copy_skill_files(read, arguments, home)['current'], ['page.tsx', 'paper.py'])
            with open(os.path.join(target, 'page.tsx'), 'w') as changed:
                changed.write('old page')
            self.assertEqual(copy_skill_files(read, arguments, home)['copied'], ['page.tsx'])
            self.assertEqual(reads, [('paper.tsx', 0)])

    def test_guest_called_host_tool_denials(self):
        from guest.hermes.bridge import _split_tools
        remote = {"id": str(uuid4()), "name": "connector.mail.search",
                  "arguments": {"query": "newer_than:3d"}}
        # A changed declaration and a call the model did not make fail closed.
        changed = {**MAIL_SEARCH, "function": {**MAIL_SEARCH["function"], "description": "x"}}
        with self.assertRaisesRegex(HostProtocolError, "changed locally"):
            _split_tools([changed], [MAIL_SEARCH])
        # Pinned Hermes drops an empty required list; that is the same tool.
        optional = {**MAIL_SEARCH, "function": {**MAIL_SEARCH["function"], "parameters": {
            **MAIL_SEARCH["function"]["parameters"], "required": []}}}
        without = {**optional, "function": {**optional["function"], "parameters": {
            k: v for k, v in optional["function"]["parameters"].items() if k != "required"}}}
        self.assertFalse(_split_tools([without], [optional]))
        self.assertFalse(_split_tools([optional], [optional]))
        with self.assertRaisesRegex(HostProtocolError, "changed locally"):
            _split_tools([without], [MAIL_SEARCH])
        # Nothing reached the host, so nothing is pending to call.
        _host, bridge = self.bridge(host_tools=[MAIL_SEARCH])
        with self.assertRaisesRegex(HostProtocolError, "no pending"):
            bridge.call_tool("connector.mail.search", remote["arguments"])

        _host, bridge = self.bridge(host_tools=[MAIL_SEARCH])
        bridge.hold_call(remote, 1)
        with self.assertRaisesRegex(HostProtocolError, "no pending"):
            bridge.call_tool("connector.mail.search", {"query": "other"})
        with self.assertRaises(HostProtocolError):  # the first failure ends the turn
            bridge.call_tool("connector.mail.search", remote["arguments"])

        # A host that answers the call with a terminal instead of a result ends the turn.
        host, bridge = self.bridge(host_tools=[MAIL_SEARCH])

        def deny():
            call = FrameReader(host).read()
            _send_frame(host, {"operation": "model.event", "schema": 2, "request": call["request"],
                               "round": call["round"], "type": "terminal", "outcome": "denied"})
        bridge.hold_call(remote, 1)
        thread = threading.Thread(target=deny)
        thread.start()
        with self.assertRaisesRegex(HostProtocolError, "another event"):
            bridge.call_tool("connector.mail.search", remote["arguments"])
        thread.join(timeout=2)


class HermesBootstrapTests(SimpleTestCase):


    def test_provider_credentials_proxy_routing_and_kernel_stdin_are_isolated(self):
        environment = {
            "OPENAI_API_KEY": "secret", "ANTHROPIC_AUTH_TOKEN": "secret",
            "AWS_SECRET_ACCESS_KEY": "secret", "GOOGLE_APPLICATION_CREDENTIALS": "/secret",
            "HTTPS_PROXY": "http://proxy", "UNRELATED": "kept",
            "HERMES_BUNDLED_PLUGINS": "/run/workspace/hermes/plugins", "SECURITY_GUIDANCE_DISABLE": "1",
        }
        with mock.patch.dict(os.environ, environment, clear=True):
            clear_provider_environment()
            self.assertNotIn("OPENAI_API_KEY", os.environ)
            self.assertNotIn("ANTHROPIC_AUTH_TOKEN", os.environ)
            self.assertNotIn("AWS_SECRET_ACCESS_KEY", os.environ)
            self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", os.environ)
            self.assertNotIn("HTTPS_PROXY", os.environ)
            self.assertEqual(os.environ["UNRELATED"], "kept")
            self.assertEqual(os.environ["HERMES_DISABLE_LAZY_INSTALLS"], "1")
            self.assertEqual(os.environ["HERMES_SAFE_MODE"], "1")
            self.assertNotIn("HERMES_BUNDLED_PLUGINS", os.environ)
            self.assertNotIn("SECURITY_GUIDANCE_DISABLE", os.environ)
            self.assertEqual(os.environ["TERMINAL_ENV"], "local")
            self.assertEqual(os.environ["TERMINAL_CWD"], WORKSPACE_HOME)
        # An execute_code cell reads an empty stdin, not the kernel's request
        # pipe. The stand-in keeps pinned Hermes's request loop line and imports.
        runner = ("import json\nimport os\nimport sys\n\ndef main():\n" + KERNEL_PROTOCOL_LOOP
                  + "        exec(json.loads(line)['code'])\n        sys.stdout.flush()\n\nmain()\n")
        kernel = SimpleNamespace(KERNEL_RUNNER_SOURCE=runner)
        with mock.patch.dict("sys.modules", {"tools": SimpleNamespace(code_kernel=kernel),
                                             "tools.code_kernel": kernel}):
            close_kernel_stdin()
            close_kernel_stdin()
        self.assertEqual(kernel.KERNEL_RUNNER_SOURCE.count("os.dup2(_null, 0)"), 1)
        cells = "".join(json.dumps({"code": code}) + "\n" for code in (
            "print(repr(open('/dev/stdin').read() + sys.stdin.read()))", "print('next cell')"))
        result = subprocess.run([sys.executable, "-c", kernel.KERNEL_RUNNER_SOURCE], input=cells,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.stdout.splitlines(), ["''", "next cell"], result.stderr)
        # The kernel gets its RPC token in a file that the tool stubs remove at import, before the first cell.
        # Its environment, /proc/self/environ and a process that a cell starts do not hold the token; the stubs do.
        token = "kernel-" + uuid4().hex
        env_module = SimpleNamespace(_build_child_env=lambda **values: {
            "PATH": os.environ["PATH"], "HERMES_RPC_TOKEN": values["rpc_token"], "PYTHONPATH": values["tmpdir"]})
        stubs = '"""Stubs."""\nimport os\n\ndef token():\n    return os.environ.get("HERMES_RPC_TOKEN", "")\n'
        tool_module = SimpleNamespace(generate_hermes_tools_module=lambda tools, transport="uds": stubs)
        cell = ("import hermes_tools, subprocess\nprint([hermes_tools.token() == %r, 'HERMES_RPC_TOKEN' in os.environ, "
                "%r in open('/proc/self/environ').read(), %r in subprocess.run(['env'], capture_output=True, "
                "text=True).stdout, os.path.exists(os.path.join(os.path.dirname(hermes_tools.__file__), '.hermes-rpc-token'))])"
                % (token, token, token))
        with mock.patch.dict("sys.modules", {"tools": SimpleNamespace(
                code_execution_env=env_module, code_execution_tool=tool_module)}), tempfile.TemporaryDirectory() as folder:
            hide_kernel_rpc_token()
            hide_kernel_rpc_token()
            child_env = env_module._build_child_env(rpc_endpoint="socket", rpc_token=token, tmpdir=folder,
                                                    child_python=sys.executable)
            Path(folder, "hermes_tools.py").write_text(tool_module.generate_hermes_tools_module([]))
            Path(folder, "runner.py").write_text(kernel.KERNEL_RUNNER_SOURCE)
            result = subprocess.run([sys.executable, os.path.join(folder, "runner.py")], env=child_env,
                                    input=json.dumps({"code": cell}) + "\n", capture_output=True, text=True, timeout=10)
            self.assertEqual(result.stdout.splitlines(), [repr([True, False, False, False, False])], result.stderr)
            with self.assertRaisesRegex(RuntimeError, "token read"):
                tool_module.generate_hermes_tools_module([], transport="file")
        from guest.hermes.bootstrap import without_rpc_tokens
        self.assertEqual(without_rpc_tokens(f"saw {token}."), "saw [Hermes RPC token].")
        with mock.patch.dict("sys.modules", {"tools": SimpleNamespace(code_kernel=SimpleNamespace(
                KERNEL_RUNNER_SOURCE="def main(): pass\n")), "tools.code_kernel": SimpleNamespace(
                KERNEL_RUNNER_SOURCE="def main(): pass\n")}), self.assertRaisesRegex(RuntimeError, "request loop"):
            close_kernel_stdin()


    def test_agent_fails_closed_when_upstream_expands_a_local_toolset(self):
        # An internal issue, ADR 0300: one runner serves several turns at once. Each turn's host tools live in
        # Hermes's tool overlay of its own session, so a turn sees and calls only its own, and a
        # turn close drops only its own. The fake models the pinned registry's session overlay;
        # the seam check holds Hermes to the names it uses.
        from contextlib import contextmanager
        from contextvars import ContextVar
        from guest.hermes import turn_scope
        from guest.hermes.bootstrap import HOST_TOOLSET, TURN_MARKER, drop_turn_tools, register_host_tools
        session = ContextVar("session", default=None)

        @contextmanager
        def session_tool_scope(scope):
            token = session.set(scope)
            try:
                yield
            finally:
                session.reset(token)

        class Registry:
            def __init__(self):
                self.tools, self.scoped = {"read_file": SimpleNamespace(toolset="file")}, {}

            def merged(self):
                return {**self.tools, **self.scoped.get(session.get(), {})}

            def register(self, *, name, toolset, schema, handler, description="", scope=None):
                slot = self.tools if scope is None else self.scoped.setdefault(scope, {})
                slot[name] = SimpleNamespace(toolset=toolset, handler=handler)

            def deregister(self, name, *, scope=None):
                (self.tools if scope is None else self.scoped.get(scope, {})).pop(name, None)

            def get_entry(self, name, *, scope=None):
                return {**self.tools, **self.scoped.get(scope, {})}.get(name) if scope else self.merged().get(name)

            def get_tool_names_for_toolset(self, toolset):
                return sorted(name for name, entry in self.merged().items() if entry.toolset == toolset)

        registry = Registry()
        self.enterContext(mock.patch.dict("sys.modules", {"tools.registry": SimpleNamespace(
            registry=registry, session_tool_scope=session_tool_scope)}))
        declare = lambda *names: [{"type": "function", "function": {
            "name": name, "description": "", "parameters": {"type": "object"}}} for name in names]
        bridges = [SimpleNamespace(call_tool=mock.Mock(return_value=f"from turn {index}")) for index in (0, 1)]
        scopes = [turn_scope.TurnScope(bridge=bridge, config={}) for bridge in bridges]
        turns = [turn_scope.enter(scopes[0])]
        register_host_tools(declare("connector.a", "connector.b"), scopes[0].key)
        turns.append(turn_scope.enter(scopes[1]))
        register_host_tools(declare("connector.a"), scopes[1].key)
        self.assertEqual(registry.get_tool_names_for_toolset(HOST_TOOLSET), ["connector.a"])
        self.assertEqual(registry.get_entry("connector.a").handler({"q": 1}), "from turn 1")
        bridges[1].call_tool.assert_called_once_with("connector.a", {"q": 1})
        bridges[0].call_tool.assert_not_called()
        drop_turn_tools(scopes[1].key)
        turn_scope.leave(turns.pop())
        self.assertEqual(registry.get_tool_names_for_toolset(HOST_TOOLSET), ["connector.a", "connector.b"])
        self.assertEqual(registry.get_entry("connector.b").handler({}), "from turn 0")
        self.assertIn(TURN_MARKER, registry.scoped[scopes[0].key])
        drop_turn_tools(scopes[0].key)
        turn_scope.leave(turns.pop())
        self.assertEqual(registry.get_tool_names_for_toolset(HOST_TOOLSET), [])
        self.assertEqual(registry.scoped, {scopes[0].key: {}, scopes[1].key: {}})
        with self.assertRaisesRegex(RuntimeError, "No turn is active"):
            turn_scope.required()
        # A tool that upstream adds to a local toolset refuses the runner's surface.
        from guest.hermes.bridge import _split_tools
        declared = [{"type": "function", "function": {"name": name, "description": "", "parameters": {"type": "object"}}}
                    for name in sorted(GUEST_LOCAL_NAMES | {"web_search"})]
        with self.assertRaisesRegex(HostProtocolError, "Local tool declarations changed"):
            _split_tools(declared, ())
        # Only the server's own tools register: the resource and prompt utilities use methods
        # the route proxy refuses, and a credential never reaches the guest's configuration.
        servers = []
        discovery = SimpleNamespace(register_mcp_servers=servers.append)
        registered_handlers = []
        entry = SimpleNamespace(name="mcp__tracker__create_issue", toolset="mcp-tracker", schema={},
            handler=mock.Mock(), check_fn=None, requires_env=(), is_async=False,
            description="", emoji="", max_result_size_chars=None, dynamic_schema_overrides=None)
        tool_registry = SimpleNamespace(get_tool_names_for_toolset=lambda toolset: [entry.name],
            get_entry=lambda name: entry, register=lambda **values: registered_handlers.append(values))
        with mock.patch.dict("sys.modules", {"tools.mcp_tool_discovery": discovery,
                                             "tools.registry": SimpleNamespace(registry=tool_registry)}):
            from guest.hermes.bootstrap import register_proxy_mcp
            self.assertEqual(register_proxy_mcp(("tracker",)), frozenset({"mcp__tracker__create_issue"}))
        self.assertEqual(servers, [{"tracker": {
            "url": "http://10.77.0.1:15005/mcp/tracker", "connect_timeout": 30, "timeout": 120,
            "tools": {"resources": False, "prompts": False}}}])
        # Approval stays inside the original native tool call, without a second model
        # round. Only the exact pending response is repeated, with unchanged arguments.
        from guest.hermes.protocol import MCP_APPROVAL_WAITING
        pending = json.dumps({"result": MCP_APPROVAL_WAITING})
        complete = json.dumps({"result": "Project found"})
        wrapped = registered_handlers[0]["handler"]
        entry.handler.side_effect = [pending, pending, complete]
        arguments = {"project_id": "group/project"}
        with mock.patch("guest.hermes.bootstrap.time.sleep") as sleep:
            self.assertEqual(wrapped(arguments), complete)
        self.assertEqual(entry.handler.call_args_list, [mock.call(arguments)] * 3)
        self.assertEqual(sleep.call_args_list, [mock.call(0.25)] * 24)
        # Provider errors, declined/unknown outcomes and normal data are never retried.
        for terminal in (json.dumps({"error": "declined"}), json.dumps({"error": "unknown"}),
                         json.dumps({"result": "already completed"}), "not JSON", {"_multimodal": True}):
            entry.handler.reset_mock(side_effect=True)
            entry.handler.return_value = terminal
            self.assertEqual(wrapped(arguments), terminal)
            entry.handler.assert_called_once_with(arguments)
        entry.handler.reset_mock(side_effect=True)
        entry.handler.return_value = pending
        with mock.patch("guest.hermes.bootstrap.time.monotonic", side_effect=[0, 240]), mock.patch(
                "guest.hermes.bootstrap.time.sleep") as sleep:
            self.assertIn("Approval wait ended", wrapped(arguments))
            sleep.assert_not_called()
        entry.handler.assert_called_once_with(arguments)
        with mock.patch("guest.hermes.bootstrap.time.sleep", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            wrapped(arguments)

        with self.subTest("wait_for_mcp_approval_interrupts_between_3s_polls"):
            from guest.hermes import bootstrap
            sleeps, flag, calls = [], [False], [0]
            def fake_sleep(sec):
                sleeps.append(sec)
                flag[0] = len(sleeps) == 2
            def waiting(_args, **_kw):
                calls[0] += 1
                return json.dumps({"result": MCP_APPROVAL_WAITING})
            imod = SimpleNamespace(is_interrupted=lambda: flag[0])
            with (mock.patch.dict("sys.modules", {"tools": SimpleNamespace(interrupt=imod), "tools.interrupt": imod}),
                  mock.patch.object(bootstrap.time, "sleep", side_effect=fake_sleep)):
                self.assertIn("error", json.loads(bootstrap._wait_for_mcp_approval(waiting)({})))
            self.assertEqual((calls[0], sleeps), (1, [0.25, 0.25]))

        with self.subTest("hermes_tools_close_isolates_per_process_and_per_task_failures"):
            from contextlib import ExitStack
            from guest.hermes import bootstrap, tool_runner, turn_scope
            killed, shutdowns, cleanups, left = [], [], [], []
            def _boom_first(log, key):
                log.append(key)
                if key in ("p1", "t1"):
                    raise RuntimeError(f"{key} boom")
            reg = SimpleNamespace(
                list_sessions=lambda: [{"session_id": p, "status": "running", "owner_task_id": t}
                                       for p, t in (("p1", "t1"), ("p2", "t2"))],
                kill_process=lambda sid: _boom_first(killed, sid),
            )
            obj = object.__new__(tool_runner.HermesTools)
            obj.mcp_manager, obj.company, obj.labels_held, obj.pinned_plugin_tools = mock.Mock(), mock.Mock(), (), []
            obj.scope, obj.entered = SimpleNamespace(key="/run/platform-turn/99"), ExitStack()
            obj.entered.callback(lambda: left.append(True))
            mods = {
                "tools": SimpleNamespace(),
                "tools.code_kernel": SimpleNamespace(shutdown_kernels_for_owner=lambda t: _boom_first(shutdowns, t)),
                "tools.process_registry": SimpleNamespace(process_registry=reg),
                "tools.terminal_tool_lifecycle": SimpleNamespace(cleanup_vm=lambda t: _boom_first(cleanups, t)),
            }
            with (mock.patch.dict("sys.modules", mods), mock.patch.object(bootstrap, "close_proxy_mcp"),
                  mock.patch.object(bootstrap, "drop_turn_tools"), mock.patch.object(bootstrap, "unpin_plugin_tools"),
                  mock.patch.object(turn_scope, "leave", side_effect=lambda s: s.close())):
                obj.close(["t1", "t2"])
            self.assertEqual((killed, shutdowns, cleanups, left), (["p1", "p2"], ["t1", "t2"], ["t1", "t2"], [True]))
            obj.mcp_manager.close.assert_called_once()
            obj.company.close.assert_called_once()


    def test_turn_carries_a_catalog_larger_than_a_round_table(self):
        """The host's catalog, which this guest defers behind its own search:
        two connections of one provider carry more lanes than a round declares."""
        from guest.hermes.protocol import MAX_HOST_TOOLS, MAX_TOOLS, validate_turn

        def declaration(index):
            return {**MAIL_SEARCH, "function": {
                **MAIL_SEARCH["function"], "name": f"connector.account{index}.mail"}}
        carried = [declaration(index) for index in range(MAX_TOOLS + 4)]
        self.assertEqual(validate_turn(_turn(host_tools=carried))["host_tools"], carried)
        with self.assertRaises(HostProtocolError):
            validate_turn(_turn(host_tools=[declaration(index)
                                            for index in range(MAX_HOST_TOOLS + 1)]))


    def test_turn_host_tools_are_closed(self):
        from guest.hermes.protocol import validate_turn
        self.assertEqual(validate_turn(_turn(host_tools=[MAIL_SEARCH]))["host_tools"], [MAIL_SEARCH])
        # ADR 0230: the proxy MCP labels are sorted, unique and closed.
        self.assertEqual(validate_turn({**_turn(), "mcp_servers": ["docs", "tracker"]})["mcp_servers"], ["docs", "tracker"])
        for labels in ([], ["tracker", "docs"], ["Docs"], "docs"):
            with self.subTest(labels=labels), self.assertRaisesRegex(HostProtocolError, "MCP servers"):
                validate_turn({**_turn(), "mcp_servers": labels})
        local_name = {**MAIL_SEARCH, "function": {**MAIL_SEARCH["function"], "name": "read_file"}}
        for tools in ([], [MAIL_SEARCH, MAIL_SEARCH], [local_name], [{"type": "function"}],
                      [{**MAIL_SEARCH, "extra": 1}]):
            with self.subTest(tools=tools), self.assertRaises(HostProtocolError):
                validate_turn(_turn(host_tools=tools))
        self._check_guest_tool_ergonomics()

    def _check_guest_tool_ergonomics(self):
        from guest.hermes.bridge import OMITTED, _bounded_result
        from guest.hermes.protocol import MAX_RECORD_BYTES, canonical_json
        from guest.hermes.tool_runner import (
            HermesTools, _enrich_patch_error, _sanitize_path_arg,
        )

        for raw, exp in (('  "/run/workspace/home/foo.py\\n"  ', '/run/workspace/home/foo.py'),
                         ('run/workspace/home/docs/a.md\\r\\n', '/run/workspace/home/docs/a.md'),
                         ("'notes.txt\\t'", 'notes.txt'), ('/tmp/a.py\n\t', '/tmp/a.py'),
                         ('src/app.py', 'src/app.py'), ("'", "'"), ('', ''), (123, 123)):
            self.assertEqual(_sanitize_path_arg(raw), exp)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'sample.py'
            path.write_text('title = \u201chello\u201d \u2014 world\u00a0ok\ndef compute_billing_totals():  # ' + 'z' * 400 + '\n', encoding='utf-8')
            (rel_dir := Path(tmp) / 'src').mkdir()
            (rel_dir / 'app.py').write_text('def handle_webhook():\n    return 200\n', encoding='utf-8')
            err_json = json.dumps({'success': False, 'error': 'old_string not found in file'})
            enriched = json.loads(_enrich_patch_error(err_json, {'path': str(path), 'old_string': 'def compute_billing_totals(): return 0'}))['error']
            nearest = next(ln for ln in enriched.splitlines() if ln.startswith('Nearest match: line 2:'))
            self.assertLessEqual(len(nearest.split(': ', 2)[2].encode('utf-8')), 200)
            self.assertIn('The file may have changed since you last read it.', enriched)
            self.assertNotIn('confusables', enriched.lower())
            self.assertNotIn('confusables', json.loads(_enrich_patch_error(err_json, {'path': str(path), 'old_string': 'no_such_symbol_here'}))['error'].lower())
            self.assertIn('Nearest match: line 1: def handle_webhook():',
                          json.loads(_enrich_patch_error(err_json, {'path': 'src/app.py', 'old_string': 'def handle_webhook(): pass'}, base_dir=tmp))['error'])
            conf = json.loads(_enrich_patch_error(err_json, {'path': str(path), 'old_string': 'title = "hello" - world ok'}))['error']
            self.assertTrue('Nearest match: line 1:' in conf and 'confusables' in conf.lower())
            for raw_err, args, bdir in ((json.dumps({'success': False, 'error': 'Permission denied'}), {'path': str(path), 'old_string': 'x'}, None),
                                        (json.dumps({'success': False, 'error': 'File not found: sample.py'}), {'path': str(path), 'old_string': 'x'}, None),
                                        (err_json, {'path': str(Path(tmp) / 'missing.py'), 'old_string': 'x'}, None),
                                        (err_json, {'path': '../sample.py', 'old_string': 'def compute_billing_totals():'}, rel_dir)):
                self.assertEqual(_enrich_patch_error(raw_err, args, base_dir=bdir), raw_err)

        seen = []
        tools = HermesTools.__new__(HermesTools)
        tools.scope, tools.own_note, tools.stores, tools.enabled = SimpleNamespace(task=lambda c: 't-' + c, key='k'), True, {}, []
        tools.budget = SimpleNamespace(resolve_threshold=lambda _n: 100_000)
        tools.model_tools = SimpleNamespace(handle_function_call=lambda n, a, **_: seen.append((n, a)) or '{"success": true}')
        with mock.patch.dict('sys.modules', {
            'agent.tool_executor': SimpleNamespace(_ensure_file_checkpoint=None),
            'agent.turn_explainers': SimpleNamespace(_extract_landed_file_mutation_paths=None, file_mutation_result_landed=None),
            'tools.terminal_tool_lifecycle': SimpleNamespace(get_active_env=lambda _t: None),
            'tools.tool_result_storage': SimpleNamespace(maybe_persist_tool_result=lambda content, **_: content),
        }):
            tools.call('read_file', {'path': ' "run/workspace/home/a.txt\\n" '}, task_id='t', call_id=str(uuid4()))
        self.assertEqual(seen, [('read_file', {'path': '/run/workspace/home/a.txt'})])

        base = {'role': 'tool', 'tool_call_id': str(uuid4()), 'name': 'terminal'}
        big = {**base, 'content': 'HEAD_LINE\n' + ('m' * 40_000) + '\nFINAL_ERROR: Boom!'}
        bounded = _bounded_result(big)
        self.assertTrue(bounded.startswith('HEAD_LINE\n') and OMITTED.split('{omitted}')[0] in bounded and bounded.endswith('\nFINAL_ERROR: Boom!'))
        self.assertLessEqual(len(canonical_json({**big, 'content': bounded}, limit=MAX_RECORD_BYTES)), MAX_RECORD_BYTES)
        img = {**base, 'content': 'before data:image/png;base64,' + ('A' * 50_000) + ' after'}
        stripped = _bounded_result(img)
        self.assertTrue('[inline base64 image stripped:' in stripped and 'A' * 200 not in stripped and stripped.startswith('before ') and stripped.endswith(' after'))
        self.assertLessEqual(len(canonical_json({**img, 'content': stripped}, limit=MAX_RECORD_BYTES)), MAX_RECORD_BYTES)
        small = {**base, 'content': 'ok data:image/png;base64,' + ('B' * 200)}
        self.assertEqual(_bounded_result(small), small['content'])
        esc = {**base, 'content': 'H"' + ('\\n"' * 8_000) + 'T"'}
        esc_bounded = _bounded_result(esc)
        marker = OMITTED.split('{omitted}')[0]
        self.assertTrue(esc_bounded.startswith('H"') and esc_bounded.endswith('T"') and marker in esc_bounded)
        head_part, tail_part = esc_bounded.split(marker, 1)
        self.assertTrue(len(head_part) > 1000 and len(tail_part) > 1000)
        self.assertLess(len(head_part) + len(tail_part), len(esc['content']))
        self.assertLessEqual(len(canonical_json({**esc, 'content': esc_bounded}, limit=MAX_RECORD_BYTES)), MAX_RECORD_BYTES)
