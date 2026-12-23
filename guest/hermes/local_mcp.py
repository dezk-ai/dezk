"""Guest-local MCP servers through Hermes's own MCP client (ADR 0230 slice 10).

The workspace's closed configuration names each server as an argument vector.
Hermes's ``register_mcp_servers`` starts the servers over stdio at the first
``mcp_list_tools`` or ``mcp_call_tool`` call of a turn, and the turn's close
stops them. The model keeps the two fixed tools; Hermes's ``mcp__`` tools of
these servers are never on the model's tool surface.

This code is part of the untrusted guest. It is not a broker or a boundary.
"""

from dataclasses import dataclass
import importlib
import json
from pathlib import Path
import re

from .protocol import HostProtocolError, canonical_json, decode_json

try:
    _overlay = (importlib.import_module('.hermes_overlay', __package__) if __package__
                else importlib.import_module('hermes_overlay'))
except ModuleNotFoundError as exc:
    if exc.name != (f'{__package__}.hermes_overlay' if __package__ else 'hermes_overlay'):
        raise
    _overlay = None


CONFIG_PATH = Path("/run/workspace/home/.config/agent-platform/mcp.json")
WORKSPACE_HOME = Path("/run/workspace/home")
MAX_CONFIG_BYTES = 64 * 1024
MAX_RESULT_BYTES = 16 * 1024
MAX_SERVERS = 8
MAX_COMMAND_PARTS = 32
# Each tool call answers within this time, as with the earlier client.
CALL_TIMEOUT = 5.0
# Hermes runs its OSV malware check of an npx or uvx server (at most 12 s) before
# the server starts, so the connect bound is longer than the call bound.
CONNECT_TIMEOUT = 15.0
NAME_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
# A local server's Hermes name. Hermes keeps one table of MCP servers, so this prefix keeps
# a local server apart from the turn's proxy servers, which Hermes knows by their label.
HERMES_PREFIX = "local-"


class LocalMCPError(RuntimeError):
    """A guest-local server or its configuration violated the bounded profile."""


def _closed(value, fields, message):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise LocalMCPError(message)


@dataclass(frozen=True)
class ServerSpec:
    name: str
    command: tuple[str, ...]
    env: tuple[tuple[str, str], ...] = ()


def load_server_specs(path=CONFIG_PATH):
    """Read the user-owned closed configuration without invoking a shell."""
    path = Path(path)
    try:
        with path.open("rb") as source:
            raw = source.read(MAX_CONFIG_BYTES + 1)
    except FileNotFoundError:
        return ()
    if not raw or len(raw) > MAX_CONFIG_BYTES:
        raise LocalMCPError("Local MCP configuration exceeds its byte limit.")
    try:
        value = decode_json(raw, limit=MAX_CONFIG_BYTES)
    except HostProtocolError as exc:
        raise LocalMCPError("Local MCP configuration is invalid.") from exc
    _closed(value, {"servers"}, "Local MCP configuration is invalid.")
    servers = value["servers"]
    if not isinstance(servers, dict) or not 1 <= len(servers) <= MAX_SERVERS:
        raise LocalMCPError("Local MCP server count is invalid.")
    result = []
    for name, entry in servers.items():
        if not isinstance(name, str) or NAME_PATTERN.fullmatch(name) is None:
            raise LocalMCPError("Local MCP server name is invalid.")
        if not isinstance(entry, dict):
            raise LocalMCPError("Local MCP server configuration is invalid.")
        if _overlay is not None:
            env = _overlay.parse_server_env(entry, LocalMCPError)
        else:
            if set(entry) != {"command"}:
                raise LocalMCPError("Local MCP server configuration is invalid.")
            env = ()
        if "command" not in entry:
            raise LocalMCPError("Local MCP server configuration is invalid.")
        command = entry["command"]
        if (not isinstance(command, list) or not 1 <= len(command) <= MAX_COMMAND_PARTS
                or any(not isinstance(part, str) or not part or "\x00" in part
                       for part in command)):
            raise LocalMCPError("Local MCP command is invalid.")
        result.append(ServerSpec(name=name, command=tuple(command), env=env))
    return tuple(result)


def hermes_server_config(spec):
    """The Hermes ``mcp_servers`` entry of one local server: an argument vector in the
    workspace home, no added environment, no sampling or elicitation, and only the
    server's own tools."""
    return {
        "command": spec.command[0], "args": list(spec.command[1:]), "cwd": str(WORKSPACE_HOME),
        "timeout": CALL_TIMEOUT, "connect_timeout": CONNECT_TIMEOUT,
        "sampling": {"enabled": False}, "elicitation": {"enabled": False},
        "tools": {"resources": False, "prompts": False},
    }


class LocalMCPManager:
    """The configured local servers behind the two fixed Hermes tools.

    ``reserved`` names the turn's proxy MCP labels; a local server whose Hermes name
    equals one is unavailable for the turn.
    """

    def __init__(self, specs, reserved=(), fetch_env=None):
        self.specs = {spec.name: spec for spec in specs}
        self.reserved = frozenset(reserved)
        self.fetch_env = fetch_env
        self.started = None

    @classmethod
    def from_path(cls, path=CONFIG_PATH, reserved=(), fetch_env=None):
        return cls(load_server_specs(path), reserved=reserved, fetch_env=fetch_env)

    @property
    def enabled(self):
        return bool(self.specs)

    @staticmethod
    def hermes_name(name):
        return HERMES_PREFIX + name

    def _start(self):
        """Start every configured server once in this turn with Hermes's client."""
        if self.started is not None:
            return self.started
        from tools.mcp_tool_discovery import register_mcp_servers
        if _overlay is not None:
            servers = _overlay.build_mcp_servers(self, hermes_server_config)
        else:
            servers = {self.hermes_name(name): hermes_server_config(spec) for name, spec in self.specs.items()
                       if self.hermes_name(name) not in self.reserved}
        self.started = frozenset(servers)
        if servers:
            register_mcp_servers(servers)
        return self.started

    def _tools(self, name):
        """The server-declared tools Hermes registered for one local server, by MCP name."""
        hermes = self.hermes_name(name)
        if hermes not in self._start():
            return None
        from tools import mcp_tool
        from tools.mcp_tool_schema import mcp_prefixed_tool_name
        from tools.mcp_tool_scope import _resolve_server_key
        from tools.registry import registry
        server = mcp_tool._servers.get(_resolve_server_key(hermes))
        if server is None or server.session is None:
            return None
        registered = set(registry.get_tool_names_for_toolset(f"mcp-{hermes}"))
        tools = {}
        for tool in server._tools:
            entry = registry.get_entry(mcp_prefixed_tool_name(hermes, tool.name))
            # Hermes's own scan or filter may leave a listed tool unregistered.
            if entry is not None and entry.name in registered and tool.name not in tools:
                tools[tool.name] = entry
        return tools

    def list_tools(self, **_kwargs):
        catalog, unavailable = {}, []
        for name in sorted(self.specs):
            tools = self._tools(name)
            if tools is None:
                unavailable.append(name)
                continue
            catalog[name] = [{"name": tool, "description": entry.schema.get("description", ""),
                              "inputSchema": entry.schema.get("parameters", {})}
                             for tool, entry in tools.items()]
        value = {"servers": catalog}
        if unavailable:
            value["unavailable"] = unavailable
        try:
            return canonical_json(value, limit=MAX_RESULT_BYTES).decode("utf-8")
        except HostProtocolError as exc:
            raise LocalMCPError("Local MCP catalog exceeds its byte limit.") from exc

    def call_tool(self, server, name, arguments_json="{}", **_kwargs):
        if server not in self.specs:
            raise LocalMCPError("Local MCP server is not configured.")
        try:
            arguments = decode_json(arguments_json.encode("utf-8"), limit=MAX_RESULT_BYTES)
        except (AttributeError, UnicodeError, HostProtocolError) as exc:
            raise LocalMCPError("Local MCP tool arguments are invalid.") from exc
        if not isinstance(arguments, dict):
            raise LocalMCPError("Local MCP tool arguments must be an object.")
        tools = self._tools(server)
        if tools is None:
            raise LocalMCPError("Local MCP server is unavailable.")
        entry = tools.get(name) if isinstance(name, str) else None
        if entry is None:
            raise LocalMCPError("Local MCP tool is not declared by this server.")
        result = entry.handler(arguments)
        if not isinstance(result, str):
            result = json.dumps(result, ensure_ascii=False)
        if len(result.encode("utf-8")) > MAX_RESULT_BYTES:
            raise LocalMCPError("Local MCP tool result exceeds its byte limit.")
        return result

    def close(self):
        """Close the servers of this turn; another turn's connections to them stay open (ADR 0300)."""
        started, self.started = self.started, None
        if started is not None:
            from .bootstrap import close_mcp_servers
            from .turn_scope import current
            close_mcp_servers(started, getattr(current(), "key", None))
