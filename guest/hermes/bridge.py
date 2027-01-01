"""Carry one host-driven turn's guest calls to the host on the turn's channel (ADR 0243)."""

import base64
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import threading
from uuid import UUID, uuid4, uuid5

try:
    _overlay = (importlib.import_module('.hermes_overlay', __package__) if __package__
                else importlib.import_module('hermes_overlay'))
except ModuleNotFoundError as exc:
    if exc.name != (f'{__package__}.hermes_overlay' if __package__ else 'hermes_overlay'):
        raise
    _overlay = None

from .protocol import (
    LOCAL_TOOL_DECLARATIONS, LOCAL_TOOL_NAMES, MCP_TOOL_DECLARATIONS, MCP_TOOL_NAMES,
    MAX_ARGUMENT_BYTES, MAX_RECORD_BYTES, MAX_TURN_BYTES, FrameReader,
    HostProtocolError, MAX_PROGRAMMATIC_READS, build_programmatic_read, build_tool_call,
    NAME_PATTERN, canonical_json, proxy_mcp_stub, single_tool_search_call, validate_event,
    validate_plugin_frame, validate_programmatic_read_result, validate_turn,
)
from .observations import GuestObservationSensor

MODEL_LABEL = "platform-fixed"
CONSOLE_LIMIT = 240


def console(line):
    """One line of the bot's own screen: the loop as it runs, inside the guest.

    Written to the worker's stdout, which the guest keeps in its console file for
    the session's terminal; nothing here reaches the host's stage records. Text is
    the model's and the user's own, shown to the owner watching their bot.
    """
    text = " ".join(str(line).split())
    if len(text) > CONSOLE_LIMIT:
        text = text[:CONSOLE_LIMIT - 1] + "…"
    print(text, flush=True)
REQUEST_NAMESPACE = UUID("12b42904-9677-4c18-811a-a87f2f29a211")
COPY_WORKSPACE_ROOT = Path('/run/workspace/home')
# The slides of a deck that file.show sends. The computer's file service renders the shown bytes
# (no IP sockets, private /tmp, no macros) and answers on a local socket that only this uid can open.
# It also calculates the formulas of an Excel file that stored no result, so that a viewer shows them.
SLIDES_SOCKET = '/run/workspace-files/local.sock'
SLIDES_DECKS = frozenset({'.pptx', '.ppt', '.odp'})
SLIDES_LIMIT = 20 * 1024 * 1024
SLIDES_SECONDS = 75


def _deck_slides(path, sha256, socket_path=SLIDES_SOCKET, operation='slides', magic=b'%PDF-'):
    """The PDF of the deck at `path` whose bytes have `sha256`, or None. Any failure shows the deck alone."""
    import socket
    try:
        relative = Path(path).relative_to(COPY_WORKSPACE_ROOT.resolve(strict=True)).as_posix()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(SLIDES_SECONDS)
            connection.connect(socket_path)
            reader = connection.makefile('rb')

            def call(op, **values):
                connection.sendall(json.dumps({'v': 1, 'id': uuid4().hex, 'op': op, **values},
                                              separators=(',', ':')).encode() + b'\n')
                answer = json.loads(reader.readline(256 * 1024))
                if type(answer) is not dict or type(answer.get('result')) is not dict:
                    raise OSError('Slides unavailable.')
                return answer['result']
            opened = call(operation, path=relative, sha256=sha256)
            handle, size, digest = opened.get('handle'), opened.get('size'), opened.get('sha256')
            if type(handle) is not str or type(size) is not int or not 0 < size <= SLIDES_LIMIT:
                raise OSError('Slides unavailable.')
            data = bytearray()
            while len(data) < size:
                block = call('chunk', handle=handle, offset=len(data), limit=min(65536, size - len(data)))
                piece = base64.b64decode(block.get('data', ''), validate=True)
                if block.get('offset') != len(data) or not piece:
                    raise OSError('Slides unavailable.')
                data += piece
            call('close', handle=handle)
        data = bytes(data)
        if len(data) != size or hashlib.sha256(data).hexdigest() != digest or not data.startswith(magic):
            return None
        return data
    except (OSError, ValueError, TypeError, UnicodeError):
        return None


def _stored_results(path, info, sha256):
    """The Excel file at `path` with the results that its formulas did not store, or None when nothing changes.
    The workspace file gets them too, when it is still the file that `info` describes."""
    data = _deck_slides(path, sha256, operation='results', magic=b'PK')
    if data is None:
        return None
    made = path.with_name(f'.{uuid4().hex}.xlsx')
    try:
        made.write_bytes(data)
        made.chmod(stat.S_IMODE(info.st_mode))
        now = path.stat()
        if (now.st_ino, now.st_size, now.st_mtime_ns) == (info.st_ino, info.st_size, info.st_mtime_ns):
            made.replace(path)
    except OSError:
        pass
    finally:
        made.unlink(missing_ok=True)
    return data
# ADR 0129: a host-offered whole tool result, saved under the workspace home.
RESULT_FILE_DIRECTORY = 'connector-results'
# A whole host result or attachment written into the workspace (ADR 0129, ADR 0141);
# 64 MiB since 2026-10-09, written chunk by chunk to disk.
RESULT_FILE_LIMIT = 64 * 1024 * 1024
RESULT_FILE_CHUNK = 1024 * 1024
RESULT_FILE_NAME = re.compile(r'[a-z0-9][a-z0-9_.-]{0,159}')




# A workspace keeps the newest RESULT_FILE_KEEP saved results and none older
# than RESULT_FILE_DAYS; nothing pruned them, so they accumulated until a reset
# (2026-10-04). Only regular files with a result-file name are removed, never
# through a link, and a failure to prune never fails the save.
RESULT_FILE_KEEP = 50
RESULT_FILE_DAYS = 30
# The names the host gives saved results (<connector>-<tool>-<call>.json|txt);
# only these are ever pruned.
SAVED_RESULT_NAME = re.compile(r'[a-z0-9][a-z0-9_-]{0,140}-[0-9a-f]{8}\.(?:json|txt)')


def _prune_result_files(directory, *, keep, now=None):
    now = time.time() if now is None else now
    entries = []
    try:
        with os.scandir(directory) as scan:
            for entry in scan:
                if entry.name == keep or not SAVED_RESULT_NAME.fullmatch(entry.name):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    entries.append((info.st_mtime, entry.name))
    except OSError:
        return
    entries.sort(reverse=True)
    for index, (modified, name) in enumerate(entries):
        if index + 1 >= RESULT_FILE_KEEP or now - modified > RESULT_FILE_DAYS * 86400:
            try:
                os.unlink(name, dir_fd=directory)
            except OSError:
                pass



class _ExistingDestination(OSError):
    """The destination name already exists; no file data was copied."""


def _copy_destination(destination):
    """Open a workspace destination directory without following path symlinks."""
    if type(destination) is not str or not destination or len(destination.encode()) > 1024:
        raise OSError('Invalid destination.')
    parts = destination.split('/')
    if (any(not part or part.startswith('.') or len(part.encode()) > 255
            or '\\' in part or '\0' in part for part in parts)):
        raise OSError('Invalid destination.')
    root = COPY_WORKSPACE_ROOT.resolve(strict=True)
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        device = os.fstat(descriptor).st_dev
        for part in parts[:-1]:
            try:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW,
                                dir_fd=descriptor)
            except FileNotFoundError:
                os.mkdir(part, 0o700, dir_fd=descriptor)
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW,
                                dir_fd=descriptor)
            if os.fstat(child).st_dev != device:
                os.close(child)
                raise OSError('Destination crosses a filesystem.')
            os.close(descriptor)
            descriptor = child
        try:
            os.stat(parts[-1], dir_fd=descriptor, follow_symlinks=False)
        except FileNotFoundError:
            return descriptor, parts[-1]
        raise _ExistingDestination('Destination exists.')
    except BaseException:
        os.close(descriptor)
        raise


# A local tool result larger than the record bound (a raw RSS feed read with
# curl, 50 to 100 KiB) failed the whole turn here as "JSON value exceeds its
# byte limit" and the host saw the guest disconnect (news case, generations
# 1129 and 1153, 2026-09-19). The host's per-record bound is MAX_RECORD_BYTES (32 KiB);
# the result is cut to fit and says so, so the model can narrow the command.
OMITTED = "\n[guest bridge: {omitted} bytes of this tool result were omitted to fit the 32 KiB record bound; " \
          "narrow the command (head, grep, a smaller range) to see more]\n"
_INLINE_BASE64_IMAGE_RE = re.compile(r'data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=]{128,}')


def _encoded_size(text):
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8")) - 2


CONSOLE_ARGUMENT_CHARS = 2000


def _console_arguments(arguments):
    """The call's arguments for the console: checked against the argument bound, then shortened."""
    rendered = canonical_json(arguments, limit=MAX_ARGUMENT_BYTES).decode()
    if len(rendered) <= CONSOLE_ARGUMENT_CHARS:
        return rendered
    return rendered[:CONSOLE_ARGUMENT_CHARS] + f'... ({len(rendered) - CONSOLE_ARGUMENT_CHARS} more characters)'


def _record_budget(message):
    """The encoded bytes that the content of this tool message can have in one turn record."""
    return MAX_RECORD_BYTES - len(canonical_json({**message, "content": ""}, limit=MAX_RECORD_BYTES)) - 2


def over_record_bound(message):
    """Whether :func:`_bounded_result` must cut the content of this tool message."""
    return _encoded_size(message["content"]) > _record_budget(message)


def _bounded_result(message):
    """Cut tool result content to the JSON-encoded turn record bound, stripping oversized inline
    base64 images first and keeping head + tail around OMITTED so trailing errors survive."""
    content, budget = message["content"], _record_budget(message)
    if _encoded_size(content) > budget:
        content = _INLINE_BASE64_IMAGE_RE.sub(
            lambda m: f'[inline base64 image stripped: {len(m.group(0))} bytes]', content)
    if _encoded_size(content) <= budget:
        canonical_json({**message, "content": content}, limit=MAX_RECORD_BYTES)
        return content
    raw = content.encode("utf-8")

    def _assemble(total):
        head_len, tail_len = (total + 1) // 2, total // 2
        head = raw[:head_len].decode("utf-8", "ignore")
        tail = raw[-tail_len:].decode("utf-8", "ignore") if tail_len > 0 else ""
        omitted = max(0, len(raw) - len(head.encode("utf-8")) - len(tail.encode("utf-8")))
        return head + OMITTED.format(omitted=omitted) + tail

    lo, hi = 0, min(len(raw), max(0, budget - _encoded_size(OMITTED.format(omitted=len(raw)))))
    bounded = _assemble(0)
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = _assemble(mid)
        if _encoded_size(candidate) <= budget:
            bounded, lo = candidate, mid + 1
        else:
            hi = mid - 1
    canonical_json({**message, "content": bounded}, limit=MAX_RECORD_BYTES)
    return bounded


def _plugin_parameters(declaration):
    function = declaration.get("function") if isinstance(declaration, dict) else None
    parameters = function.get("parameters") if isinstance(function, dict) else None
    if isinstance(parameters, dict) and parameters.get("required") == []:
        parameters = {key: value for key, value in parameters.items() if key != "required"}
    return parameters


def _split_tools(tools, host_tools, plugin_tools=(), proxy_names=frozenset()):
    """ADR 0096: a loaded company plugin's tool is re-emitted as the turn's own
    declaration, never the plugin's text, once its parameters match; the rest of
    the surface follows the pinned rules below.

    ADR 0230: ``proxy_names`` are the tools Hermes registered in the
    ``mcp-<label>`` toolsets of this turn's ``mcp_servers``. Each one declared directly is
    re-emitted as its closed stub, never the server's text; the host declares it to the model."""
    declared = {item["function"]["name"]: item for item in plugin_tools}
    if not isinstance(tools, list):
        raise HostProtocolError("Unsupported local tool surface.")
    rest, plugins, proxy = [], [], []
    for declaration in tools:
        name = (declaration.get("function", {}).get("name")
                if isinstance(declaration, dict) and isinstance(declaration.get("function"), dict) else None)
        if name in declared:
            if _plugin_parameters(declaration) != _plugin_parameters(declared[name]):
                raise HostProtocolError("Company plugin tool declaration changed locally.")
            plugins.append(declared[name])
            continue
        if name in proxy_names:
            if (set(declaration) != {"type", "function"} or declaration["type"] != "function"
                    or set(declaration["function"]) - {"name", "description", "parameters"}
                    or any(item["function"]["name"] == name for item in proxy)):
                raise HostProtocolError("Invalid local tool declaration.")
            proxy.append(proxy_mcp_stub(name))
            continue
        rest.append(declaration)
    return tuple(_split_pinned_tools(rest, host_tools, proxy_names)) + tuple(plugins) + tuple(proxy)


def _split_pinned_tools(tools, host_tools, proxy_names=frozenset()):
    """Separate the host's own declarations from the guest's local tool surface.

    Hermes declares every registered tool, so a request carries the host tools the
    turn named alongside any local ones. A host declaration must be the turn's
    declaration unchanged; it is dropped here because the host declares it itself.
    """
    if not isinstance(tools, list):
        raise HostProtocolError("Unsupported local tool surface.")
    from .catalog import BRIDGE_BY_NAME
    if {item['function']['name'] for item in host_tools} == set(BRIDGE_BY_NAME):
        bridge = [item for item in tools if item.get('function', {}).get('name') in BRIDGE_BY_NAME]
        if (len(bridge) != len(BRIDGE_BY_NAME) or any(
                _comparable(item) != _comparable(BRIDGE_BY_NAME[item['function']['name']])
                for item in bridge)):
            raise HostProtocolError('Local tool declarations changed.')
        local = [item for item in tools if item.get('function', {}).get('name') not in BRIDGE_BY_NAME]
        return tuple(_local_tool_mode(local)) + tuple(BRIDGE_BY_NAME.values())
    expected = {declaration["function"]["name"]: _comparable(declaration) for declaration in host_tools}
    local = []
    for declaration in tools:
        name = (declaration.get("function", {}).get("name")
                if isinstance(declaration, dict) and isinstance(declaration.get("function"), dict)
                else None)
        if name in expected:
            if _comparable(declaration) != expected[name]:
                raise HostProtocolError("Host tool declaration changed locally.")
            continue
        local.append(declaration)
    try:
        return _local_tool_mode(local)
    except HostProtocolError:
        pass
    host_names = sorted(expected)
    if not host_names or set(host_names) & {'tool_search', 'tool_describe', 'tool_call'}:
        raise HostProtocolError("Local tool declarations changed.")
    try:
        from tools.tool_search import ToolSearchConfig, assemble_tool_defs
        config = ToolSearchConfig.from_raw({
            'enabled': 'on', 'defer': host_names, 'listing': 'off',
            'search_default_limit': 5, 'max_search_limit': 10,
        })
        # Hermes defers every ``mcp-`` toolset tool, so this turn's proxy MCP tools are
        # counted in the search bridge's description and never declared directly.
        proxy = [proxy_mcp_stub(name) for name in sorted(proxy_names)]
        candidates = (
            list(host_tools) + proxy,
            list(LOCAL_TOOL_DECLARATIONS) + list(host_tools) + proxy,
            list(LOCAL_TOOL_DECLARATIONS) + list(MCP_TOOL_DECLARATIONS) + list(host_tools) + proxy,
        )
        expected_modes = [assemble_tool_defs(
            candidate, context_length=262144, config=config).tool_defs
            for candidate in candidates]
    except Exception as exc:
        raise HostProtocolError("Local tool search surface unavailable.") from exc
    bridge_names = {'tool_search', 'tool_describe', 'tool_call'}
    comparable_bridge = lambda values: {
        _comparable(item)['function']['name']: _comparable(item) for item in values
        if item['function']['name'] in bridge_names}
    direct_names = lambda values: {
        item['function']['name'] for item in values
        if item['function']['name'] not in bridge_names}
    if not any(comparable_bridge(tools) == comparable_bridge(mode)
               and direct_names(tools) == direct_names(mode)
               for mode in expected_modes):
        raise HostProtocolError("Local tool declarations changed.")
    platform = {item['function']['name']: item
                for item in LOCAL_TOOL_DECLARATIONS + MCP_TOOL_DECLARATIONS}
    normalized = [platform[item['function']['name']] for item in tools
                  if item['function']['name'] not in bridge_names]
    def closed(value):
        if isinstance(value, dict):
            result = {key: closed(item) for key, item in value.items()}
            if result.get('type') == 'object':
                result['additionalProperties'] = False
            return result
        if isinstance(value, list):
            return [closed(item) for item in value]
        return value
    normalized.extend(closed(item) for item in tools
                      if item['function']['name'] in bridge_names)
    return tuple(normalized)


def _comparable(declaration):
    """A declaration with an empty ``required`` list dropped.

    Pinned Hermes omits ``"required": []`` when it re-emits a schema; the two
    forms declare the same tool, and any other change is still a change.
    """
    function = declaration.get("function") if isinstance(declaration, dict) else None
    parameters = function.get("parameters") if isinstance(function, dict) else None
    if isinstance(parameters, dict) and parameters.get("required") == []:
        parameters = {key: value for key, value in parameters.items() if key != "required"}
        return {**declaration, "function": {**function, "parameters": parameters}}
    return declaration


def _local_tool_mode(tools):
    if tools == []:
        return ()
    if not isinstance(tools, list):
        raise HostProtocolError("Unsupported local tool surface.")
    names = []
    for declaration in tools:
        if (not isinstance(declaration, dict) or set(declaration) != {"type", "function"}
                or declaration.get("type") != "function"):
            raise HostProtocolError("Invalid local tool declaration.")
        function = declaration["function"]
        if (not isinstance(function, dict) or set(function) - {
                "name", "description", "parameters"} or "name" not in function
                or not isinstance(function["name"], str)):
            raise HostProtocolError("Invalid local tool declaration.")
        names.append(function["name"])
    if len(set(names)) != len(names):
        raise HostProtocolError("Unsupported local tool surface.")
    modes = (LOCAL_TOOL_DECLARATIONS, LOCAL_TOOL_DECLARATIONS + MCP_TOOL_DECLARATIONS)
    for mode in modes:
        if set(names) == {item["function"]["name"] for item in mode}:
            return mode
    if set(names) - (LOCAL_TOOL_NAMES | MCP_TOOL_NAMES):
        raise HostProtocolError("Unsupported local tool surface.")
    raise HostProtocolError("Local tool declarations changed.")


class TurnBridge:
    """The turn's channel: its admission, and the host calls of the one call that runs now."""

    def __init__(self, connection):
        self.connection = connection
        self.reader = FrameReader(connection)
        self.turn = validate_turn(self.reader.read())
        if self.turn['schema'] == 2:
            from .catalog import acknowledgement
            self.connection.sendall(canonical_json(acknowledgement(self.turn['catalog'])) + b'\n')
        # ADR 0096: exactly one frame of files per offered plugin, in order.
        self.plugin_files = tuple((entry, validate_plugin_frame(self.reader.read(), entry)["files"])
                                  for entry in self.turn.get("plugins", ()))
        # The loaded plugins' declarations; set once the agent is built.
        self.plugin_tools = ()
        # ADR 0230: the proxy MCP tools Hermes registered; set once the agent is built.
        self.proxy_mcp_names = frozenset()
        self.sensor = GuestObservationSensor(
            connection, sequence_start=self.turn.get("observation_sequence_start", 1))
        console("")
        console("=== turn: " + self.turn["text"])
        if self.turn.get("host_tools"):
            console("host tools: " + ", ".join(d["function"]["name"] for d in self.turn["host_tools"]))
        self._lock = threading.Lock()
        self._programmatic_read_count = 0
        # The one call the tool runner runs now, and the host results of that call.
        self._pending_calls = ()
        self._host_results = {}
        self._fatal_error = None
        self._own_round = 0
        if _overlay is not None:
            _overlay.init_bridge(self)

    @property
    def _round(self):
        """The next round number of the turn."""
        return self._turn_state["round"]

    @_round.setter
    def _round(self, value):
        self._turn_state["round"] = value

    def plugins_loaded(self, company):
        """ADR 0096: keep the loaded plugins' declarations and report each outcome."""
        self.plugin_tools = tuple(company.declarations)
        if company.offered:
            self.sensor.report_plugins(1, company.loads)

    def proxy_mcp_loaded(self, names):
        """ADR 0230: keep the tool names Hermes registered in the
        ``mcp-<label>`` toolsets of this turn's ``mcp_servers``."""
        names = frozenset(names)
        if not self.turn.get("mcp_servers") and names:
            raise HostProtocolError("Unsupported local tool surface.")
        if any(not isinstance(name, str) or not name.startswith("mcp__")
               or NAME_PATTERN.fullmatch(name) is None for name in names):
            raise HostProtocolError("Unsupported local tool surface.")
        self.proxy_mcp_names = names

    @property
    def cache_label(self):
        return self.turn["cache_label"]

    @property
    def host_tools(self):
        """The host tools this turn lets the guest call; the guest registers them by name."""
        if self.turn['schema'] == 2:
            from .catalog import BRIDGE_DECLARATIONS
            return BRIDGE_DECLARATIONS
        return tuple(self.turn.get("host_tools", ()))

    @property
    def host_tool_names(self):
        return frozenset(declaration["function"]["name"] for declaration in self.host_tools)

    @property
    def programmatic_read_names(self):
        return frozenset(self.turn.get("programmatic_reads", ()))

    def call_programmatic_read(self, name, arguments):
        """Run one selected host read from inside the outstanding execute_code call."""
        with self._lock:
            if self._fatal_error is not None:
                raise self._fatal_error
            if (self.turn['schema'] != 2 and name not in self.programmatic_read_names
                    or not isinstance(arguments, dict)):
                raise HostProtocolError("Programmatic host read is not available.")
            if self._programmatic_read_count >= MAX_PROGRAMMATIC_READS:
                raise HostProtocolError("Programmatic host read limit reached.")
            parents = [call for call in self._pending_calls
                       if call["name"] == "execute_code" and call["id"] not in self._host_results]
            if len(parents) != 1:
                raise HostProtocolError("Programmatic host read has no active execute_code call.")
            parent = parents[0]
            ordinal = self._programmatic_read_count + 1
            argument_bytes = canonical_json(arguments, limit=MAX_TURN_BYTES)
            call_id = str(uuid5(
                REQUEST_NAMESPACE,
                f"{parent['id']}\0{ordinal}\0{name}\0{argument_bytes.decode()}"))
            round_number = self._own_round
            request = build_programmatic_read(
                self.request_id_for_round(round_number), round_number,
                parent["id"], call_id, name, arguments)
            try:
                self.connection.sendall(canonical_json(request) + b"\n")
                result = validate_programmatic_read_result(self.reader.read(), request)
                self._programmatic_read_count = ordinal
                console(f"[host read] {name} → {len(result['content'].encode())} bytes")
                return result["content"]
            except HostProtocolError as exc:
                self._fatal_error = exc
                raise
            except (OSError, TimeoutError) as exc:
                self._fatal_error = HostProtocolError("Host channel failed.")
                raise self._fatal_error from exc

    def call_tool(self, name, arguments):
        """Run one host tool the model called this round and return its host result.

        The guest's loop decides to run it; the host executes it. The call must be one
        the host observed in the last round, unchanged, and not yet answered. Its
        result is stored like an in-round host result, so the next round neither
        resubmits nor can alter it.
        """
        if self.turn['schema'] == 2 and name == 'tool_call':
            invocation = single_tool_search_call(arguments)
            if invocation is None:
                raise HostProtocolError('Invalid host tool wrapper.')
            name, arguments = invocation['name'], invocation['arguments']
        with self._lock:
            if self._fatal_error is not None:
                raise self._fatal_error
            if self.turn['schema'] != 2 and name not in self.host_tool_names:
                raise HostProtocolError("Not a host tool.")
            call = next((item for item in self._pending_calls
                         if item["name"] == name and item["arguments"] == arguments
                         and item["id"] not in self._host_results), None)
            if call is None:
                call = next((item for item in self._pending_calls
                             if item["name"] == "tool_call"
                             and single_tool_search_call(item["arguments"]) == {"name": name, "arguments": arguments}
                             and item["id"] not in self._host_results), None)
            if call is None:
                self._fatal_error = HostProtocolError("Tool call has no pending host-observed call.")
                raise self._fatal_error
            round_number = self._own_round
            request_id = self.request_id_for_round(round_number)
            try:
                rendered = _console_arguments(arguments)
            except HostProtocolError as exc:
                raise HostProtocolError("Host tool call arguments exceed their byte limit.") from exc
            console(f"[host] {name} {rendered}")
            # ADR 0145: file.show and vision_analyze stream the workspace file to the host.
            if name in ('file.show', 'vision_analyze'):
                source_key = 'image_url' if name == 'vision_analyze' else 'path'
                return self._copy_tool(call, arguments, request_id, round_number, source_key=source_key)
            if name == 'room.skill.run':
                return self._room_skill_tool(call, request_id, round_number)
            if _overlay is not None:
                handled = _overlay.dispatch_host_tool(self, call, name, arguments, request_id, round_number)
                if handled is not _overlay.UNHANDLED:
                    return handled
            try:
                self.connection.sendall(canonical_json(
                    build_tool_call(request_id, round_number, call, result_files=True)) + b"\n")
                event = self.reader.read()
                if isinstance(event, dict) and event.get('operation') == 'tool.result_file.offer':
                    self._receive_result_file(event, request_id, round_number, call)
                    event = self.reader.read()
                event = validate_event(
                    event, request_id, round_number,
                    observed_calls=tuple((item["id"], item["name"]) for item in self._pending_calls),
                    host_result_ids=tuple(self._host_results))
                if event["type"] != "tool_result" or event["result"]["tool_call_id"] != call["id"]:
                    raise HostProtocolError("Host answered the tool call with another event.")
                self._host_results[call["id"]] = event["result"]
                console(f"[host] {name} → {len(event['result']['content'].encode())} bytes")
                return event["result"]["content"]
            except HostProtocolError as exc:
                self._fatal_error = exc
                raise
            except (OSError, TimeoutError) as exc:
                self._fatal_error = HostProtocolError("Host channel failed.")
                raise self._fatal_error from exc

    def _copy_tool(self, call, arguments, request_id, round_number, source_key):
        """Stream a guest workspace file for one host-observed copy call."""
        source = None
        size = 0
        digest = hashlib.sha256()
        slides = None
        try:
            root = COPY_WORKSPACE_ROOT.resolve(strict=True)
            selected = arguments.get(source_key)
            if type(selected) is not str or not selected or len(selected.encode()) > 1024:
                raise OSError('Invalid source path.')
            path = Path(selected)
            path = (path if path.is_absolute() else root / path).resolve(strict=True)
            if not path.is_relative_to(root):
                raise OSError('Source outside workspace.')
            flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
            if source_key == 'image_url':
                flags |= os.O_NONBLOCK  # A FIFO must refuse rather than block before fstat.
            descriptor = os.open(path, flags)
            source = os.fdopen(descriptor, 'rb')
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 1_073_741_824:
                raise OSError('Source is unavailable or too large.')
            if source_key == 'image_url':
                from io import BytesIO
                from .workspace_images import prepare_image
                prepared = prepare_image(source, arguments)
                source.close()
                source = BytesIO(prepared)
            while chunk := source.read(4_194_304):
                size += len(chunk)
                if size > 1_073_741_824:
                    raise OSError('Source exceeds transfer limit.')
                digest.update(chunk)
            source.seek(0)
            readable = True
            # Only file.show copies by `path`. The call can be named `tool_call` when the model wraps it
            # (dev, 2026-11-12), so the call's own name is not checked.
            if source_key == 'path' and path.suffix.lower() in SLIDES_DECKS and size <= SLIDES_LIMIT:
                slides = _deck_slides(path, digest.hexdigest())
            if (source_key == 'path' and path.suffix.lower() == '.xlsx' and size <= SLIDES_LIMIT
                    and (filled := _stored_results(path, info, digest.hexdigest())) is not None):
                source.close()
                source, size, digest = io.BytesIO(filled), len(filled), hashlib.sha256(filled)
        except (OSError, ValueError, UnicodeError, TypeError):
            readable = False
            if source is not None:
                source.close()

                source = None
        transfer = str(uuid4())
        common = {'schema': 1, 'request': request_id, 'round': round_number,
                  'call_id': call['id']}

        def send_frame(frame):
            raw = json.dumps(frame, sort_keys=True, separators=(',', ':'),
                             ensure_ascii=False, allow_nan=False).encode('utf-8')
            if len(raw) > 6_000_000:
                raise HostProtocolError('Tool copy frame exceeds its byte limit.')
            self.connection.sendall(raw + b'\n')

        def reply(expected_offset=None):
            event = self.reader.read()
            if event.get('operation') == 'tool.copy.ack':
                if (set(event) != {'operation', 'schema', 'request', 'round', 'call_id',
                                   'transfer', 'next_offset'}
                        or any(event.get(key) != value for key, value in common.items())
                        or event['transfer'] != transfer or event['next_offset'] != expected_offset):
                    raise HostProtocolError('Invalid tool copy acknowledgment.')
                return None
            event = validate_event(
                event, request_id, round_number,
                observed_calls=tuple((item['id'], item['name']) for item in self._pending_calls),
                host_result_ids=tuple(self._host_results))
            if event['type'] != 'tool_result' or event['result']['tool_call_id'] != call['id']:
                raise HostProtocolError('Host answered tool copy with another event.')
            self._host_results[call['id']] = event['result']
            return event['result']['content']

        try:
            send_frame(build_tool_call(request_id, round_number, call))
            if not readable:
                send_frame({**common, 'operation': 'tool.copy.error', 'reason': 'source-unavailable'})
                result = reply()
                if result is None:
                    raise HostProtocolError('Host accepted an unavailable source.')
                return result
            send_frame({**common, 'operation': 'tool.copy.begin', 'transfer': transfer,
                        'size': size, 'sha256': digest.hexdigest()})
            result = reply(0)
            if result is not None:
                return result
            offset = 0
            while chunk := source.read(4_194_304):
                sent = len(chunk)
                send_frame({**common, 'operation': 'tool.copy.chunk', 'transfer': transfer,
                            'offset': offset, 'data': base64.b64encode(chunk).decode(),
                            'sha256': hashlib.sha256(chunk).hexdigest()})
                offset += sent
                result = reply(offset)
                if result is not None:
                    return result
            if slides is not None:
                send_frame({**common, 'operation': 'tool.copy.slides_begin', 'transfer': transfer,
                            'size': len(slides), 'sha256': hashlib.sha256(slides).hexdigest()})
                result = reply(0)
                if result is not None:
                    return result
                for start in range(0, len(slides), 4_194_304):
                    piece = slides[start:start + 4_194_304]
                    send_frame({**common, 'operation': 'tool.copy.slides_chunk', 'transfer': transfer,
                                'offset': start, 'data': base64.b64encode(piece).decode(),
                                'sha256': hashlib.sha256(piece).hexdigest()})
                    result = reply(start + len(piece))
                    if result is not None:
                        return result
            send_frame({**common, 'operation': 'tool.copy.finish', 'transfer': transfer})
            result = reply()
            if result is None:
                raise HostProtocolError('Host did not finish tool copy.')
            return result
        except (OSError, TimeoutError) as exc:
            self._fatal_error = HostProtocolError('Host channel failed during tool copy.')
            raise self._fatal_error from exc
        except HostProtocolError as exc:
            self._fatal_error = exc
            raise
        finally:
            if source is not None:
                source.close()

    def _receive_result_file(self, offer, request_id, round_number, call):
        """ADR 0129: save a host-offered whole tool result under
        connector-results/ in the workspace, pulling it in checked pieces.
        The host authors the tool result that follows; this only writes."""
        common = {'schema': 1, 'request': request_id, 'round': round_number, 'call_id': call['id']}
        fields = set(common) | {'operation', 'transfer', 'name', 'size', 'sha256'}
        if (set(offer) != fields or any(offer.get(key) != value for key, value in common.items())
                or type(offer['size']) is not int or not 0 < offer['size'] <= RESULT_FILE_LIMIT
                or type(offer['sha256']) is not str or len(offer['sha256']) != 64
                or type(offer['name']) is not str or not RESULT_FILE_NAME.fullmatch(offer['name'])
                or type(offer['transfer']) is not str):
            raise HostProtocolError('Invalid result file offer.')
        transfer = offer['transfer']

        def send_frame(operation, **fields):
            self.connection.sendall(canonical_json({**common, 'operation': 'tool.result_file.' + operation,
                                                    **fields}) + b'\n')

        temporary = temporary_name = directory = None
        try:
            directory, name = _copy_destination(RESULT_FILE_DIRECTORY + '/' + offer['name'])
            temporary_name = '.result-file-' + uuid4().hex
            temporary = os.fdopen(os.open(temporary_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                                          os.O_CLOEXEC | os.O_NOFOLLOW, 0o600, dir_fd=directory), 'wb')
        except _ExistingDestination:
            send_frame('error', reason='destination-exists')
            return
        except (OSError, ValueError, UnicodeError, TypeError):
            if directory is not None:
                os.close(directory)
            send_frame('error', reason='destination-unavailable')
            return
        total, digest, failed = 0, hashlib.sha256(), False
        try:
            while total < offer['size']:
                send_frame('chunk', transfer=transfer, offset=total,
                           limit=min(RESULT_FILE_CHUNK, offer['size'] - total))
                data = self.reader.read(limit=3 * RESULT_FILE_CHUNK, string_limit=3 * RESULT_FILE_CHUNK)
                if (not isinstance(data, dict)
                        or set(data) != set(common) | {'operation', 'transfer', 'offset', 'data', 'sha256', 'eof'}
                        or data.get('operation') != 'tool.result_file.data'
                        or any(data.get(key) != value for key, value in common.items())
                        or data['transfer'] != transfer or data['offset'] != total):
                    raise HostProtocolError('Invalid result file chunk.')
                try:
                    decoded = base64.b64decode(data['data'], validate=True)
                except (ValueError, base64.binascii.Error) as exc:
                    raise HostProtocolError('Invalid result file chunk.') from exc
                if (not decoded or len(decoded) > RESULT_FILE_CHUNK or total + len(decoded) > offer['size']
                        or hashlib.sha256(decoded).hexdigest() != data['sha256']
                        or data['eof'] != (total + len(decoded) == offer['size'])):
                    raise HostProtocolError('Invalid result file chunk.')
                if not failed:
                    try:
                        temporary.write(decoded)
                    except OSError:
                        failed = True
                digest.update(decoded)
                total += len(decoded)
            if digest.hexdigest() != offer['sha256']:
                failed = True
            if not failed:
                try:
                    temporary.flush()
                    os.fsync(temporary.fileno())
                    temporary.close()
                    temporary = None
                    os.link(temporary_name, name, src_dir_fd=directory, dst_dir_fd=directory,
                            follow_symlinks=False)
                    os.fsync(directory)
                except OSError:
                    failed = True
            if not failed:
                _prune_result_files(directory, keep=name)
            send_frame('error', reason='write-failed') if failed else send_frame('finish', transfer=transfer)
        except (OSError, TimeoutError) as exc:
            self._fatal_error = HostProtocolError('Host channel failed during result file transfer.')
            raise self._fatal_error from exc
        finally:
            if temporary is not None:
                temporary.close()
            if temporary_name is not None:
                try:
                    os.unlink(temporary_name, dir_fd=directory)
                except OSError:
                    pass
            os.close(directory)

    def _room_skill_tool(self, call, request_id, round_number):
        """ADR 0292: pull the helper bundle, run it, and stream the changed files back."""
        from .room_skills import run_bundle
        transfer = str(uuid4())
        common = {'schema': 1, 'request': request_id, 'round': round_number, 'call_id': call['id']}

        def send_frame(operation, **fields):
            raw = json.dumps({**common, 'operation': 'tool.room_skill.' + operation, **fields}, sort_keys=True,
                             separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode('utf-8')
            if len(raw) > 6_000_000:
                raise HostProtocolError('Room skill frame exceeds its byte limit.')
            self.connection.sendall(raw + b'\n')

        def receive(expected, fields, large=False):
            event = self.reader.read(limit=6_000_000, string_limit=6_000_000) if large else self.reader.read()
            if event.get('operation') == 'tool.room_skill.' + expected:
                if (set(event) != set(common) | {'operation'} | fields
                        or any(event.get(key) != value for key, value in common.items())):
                    raise HostProtocolError('Invalid room skill response.')
                return event, None
            event = validate_event(
                event, request_id, round_number,
                observed_calls=tuple((item['id'], item['name']) for item in self._pending_calls),
                host_result_ids=tuple(self._host_results))
            if event['type'] != 'tool_result' or event['result']['tool_call_id'] != call['id']:
                raise HostProtocolError('Host answered the room skill run with another event.')
            self._host_results[call['id']] = event['result']
            return None, event['result']['content']

        try:
            self.connection.sendall(canonical_json(build_tool_call(request_id, round_number, call)) + b'\n')
            send_frame('begin', transfer=transfer)
            meta, final = receive('meta', {'transfer', 'size', 'sha256'})
            if final is not None:
                return final
            size = meta['size']
            if (meta['transfer'] != transfer or type(size) is not int or not 0 < size <= 4 * 1024 * 1024
                    or type(meta['sha256']) is not str or len(meta['sha256']) != 64):
                raise HostProtocolError('Invalid room skill metadata.')
            received, digest = bytearray(), hashlib.sha256()
            while len(received) < size:
                send_frame('chunk', transfer=transfer, offset=len(received), limit=min(1024 * 1024, size - len(received)))
                data, final = receive('data', {'transfer', 'offset', 'data', 'sha256', 'eof'}, large=True)
                if final is not None:
                    return final
                try:
                    piece = base64.b64decode(data['data'], validate=True)
                except (ValueError, base64.binascii.Error) as exc:
                    raise HostProtocolError('Invalid room skill chunk.') from exc
                if (data['transfer'] != transfer or data['offset'] != len(received) or not piece
                        or len(received) + len(piece) > size or hashlib.sha256(piece).hexdigest() != data['sha256']
                        or data['eof'] != (len(received) + len(piece) == size)):
                    raise HostProtocolError('Invalid room skill chunk.')
                received += piece
                digest.update(piece)
            if digest.hexdigest() != meta['sha256']:
                raise HostProtocolError('Room skill bundle changed in transfer.')
            try:
                output = run_bundle(json.loads(bytes(received)))
            except (ValueError, OSError, TypeError) as error:
                console(f'[room skill] {type(error).__name__}')
                send_frame('error', reason='run-failed')
                _, final = receive('ack', {'next_offset'})
                if final is None:
                    raise HostProtocolError('Host did not end the failed room skill run.') from error
                return final
            encoded = json.dumps(output, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
            send_frame('output', transfer=transfer, size=len(encoded), sha256=hashlib.sha256(encoded).hexdigest())
            ack, final = receive('ack', {'next_offset'})
            if final is not None:
                return final
            for start in range(0, len(encoded), 1024 * 1024):
                piece = encoded[start:start + 1024 * 1024]
                send_frame('output_chunk', transfer=transfer, offset=start,
                           data=base64.b64encode(piece).decode('ascii'), sha256=hashlib.sha256(piece).hexdigest())
                ack, final = receive('ack', {'next_offset'})
                if final is not None:
                    return final
                if ack['next_offset'] != start + len(piece):
                    raise HostProtocolError('Invalid room skill acknowledgment.')
            send_frame('finish', transfer=transfer)
            _, final = receive('ack', {'next_offset'})
            if final is None:
                raise HostProtocolError('Host did not finish the room skill run.')
            return final
        except (OSError, TimeoutError) as exc:
            self._fatal_error = HostProtocolError('Host channel failed during the room skill run.')
            raise self._fatal_error from exc
        except HostProtocolError as exc:
            self._fatal_error = exc
            raise

    def hold_call(self, call, round_number):
        """ADR 0243: the one call that the tool runner runs now, for the host calls it makes."""
        with self._lock:
            self._pending_calls = (call,)
            self._host_results = {}
            self._own_round = round_number

    def request_id_for_round(self, round_number):
        return str(uuid5(REQUEST_NAMESPACE, f"{self.cache_label}\0{round_number}"))


if _overlay is not None:
    _overlay.bind_bridge(sys.modules[__name__], TurnBridge)
