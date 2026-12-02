import json
from pathlib import Path
import sys
import tempfile
import textwrap
from types import ModuleType, SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase

from guest.hermes.local_mcp import (CALL_TIMEOUT, MAX_RESULT_BYTES, LocalMCPError, LocalMCPManager,
                                    hermes_server_config, load_server_specs)


class FakeHermesMCP:
    """Hermes's MCP client seams: discovery, the server table, the registry and shutdown."""

    def __init__(self, tools=("echo",), result="ok", connect=True):
        self.tools, self.result, self.connect = tools, result, connect
        self.registered, self.shut, self.calls, self.entries, self.servers = [], [], [], {}, {}

    def prefixed(self, server, tool):
        return f"mcp__{server.replace('-', '_')}__{tool}"

    def register_mcp_servers(self, servers):
        self.registered.append(json.loads(json.dumps(servers)))
        for server in servers:
            if not self.connect:
                continue
            listed = [SimpleNamespace(name=tool) for tool in self.tools]
            self.servers[server] = SimpleNamespace(session=object(), _tools=listed)
            for tool in self.tools:
                name = self.prefixed(server, tool)
                self.entries[name] = SimpleNamespace(
                    name=name, toolset=f"mcp-{server}",
                    schema={"name": name, "description": f"{tool} tool", "parameters": {"type": "object"}},
                    handler=lambda args, _name=name: self.calls.append((_name, args)) or self.result)

    def modules(self):
        def module(name, **values):
            value = ModuleType(name)
            value.__dict__.update(values)
            return value
        registry = SimpleNamespace(
            get_entry=self.entries.get,
            get_tool_names_for_toolset=lambda toolset: [
                name for name, entry in self.entries.items() if entry.toolset == toolset])
        return {
            "tools": module("tools"),
            "tools.mcp_tool": module("tools.mcp_tool", _servers=self.servers),
            "tools.mcp_tool_discovery": module("tools.mcp_tool_discovery",
                                               register_mcp_servers=self.register_mcp_servers),
            "tools.mcp_tool_lifecycle": module("tools.mcp_tool_lifecycle",
                                               shutdown_mcp_servers=lambda names, scope=None: self.shut.append(names)),
            "tools.mcp_tool_schema": module("tools.mcp_tool_schema", mcp_prefixed_tool_name=self.prefixed),
            "tools.mcp_tool_scope": module("tools.mcp_tool_scope", _resolve_server_key=lambda name: name),
            "tools.registry": module("tools.registry", registry=registry),
        }


class GuestLocalMCPTests(SimpleTestCase):
    def config(self, root, servers=None):
        path = Path(root) / "mcp.json"
        path.write_text(json.dumps({"servers": servers or {"notes": {"command": ["/usr/bin/python3", "s.py"]}}}))
        return path

    def manager(self, root, hermes, **kwargs):
        patch = mock.patch.dict(sys.modules, hermes.modules())
        patch.start()
        self.addCleanup(patch.stop)
        return LocalMCPManager.from_path(self.config(root, kwargs.pop("servers", None)), **kwargs)

    def test_closed_configuration_uses_an_argument_vector(self):
        with tempfile.TemporaryDirectory() as root:
            command = ["/usr/bin/python3", "-c", "x", "literal;not-a-shell"]
            specs = load_server_specs(self.config(root, {"notes": {"command": command}}))
            self.assertEqual(specs[0].command, tuple(command))
            config = hermes_server_config(specs[0])
            self.assertEqual((config["command"], config["args"]), (command[0], command[1:]))
            self.assertEqual(config["cwd"], "/run/workspace/home")
            self.assertNotIn("env", config)
            self.assertEqual(config["timeout"], CALL_TIMEOUT)
            self.assertEqual((config["sampling"], config["elicitation"]), ({"enabled": False}, {"enabled": False}))
            self.assertEqual(config["tools"], {"resources": False, "prompts": False})
            cases = (
                {"servers": {}},
                {"servers": {"bad name": {"command": ["true"]}}},
                {"servers": {"ok": {"command": "true"}}},
                {"servers": {"ok": {"command": ["true"], "env": {}}}},
                {"servers": {"ok": {"command": ["true"]}}, "extra": True},
                # The Community configuration gives a server no environment.
                {"servers": {"ok": {"command": ["true"], "env": {"TOKEN": "literal"}}}},
            )
            for index, value in enumerate(cases):
                path = Path(root) / f"invalid-{index}.json"
                path.write_text(json.dumps(value))
                with self.subTest(value=value), self.assertRaises(LocalMCPError):
                    load_server_specs(path)
            path = Path(root) / "duplicate.json"
            path.write_text(textwrap.dedent('''
                {"servers":{"one":{"command":["true"]}},
                 "servers":{"two":{"command":["true"]}}}
            ''').strip())
            with self.assertRaisesRegex(LocalMCPError, "invalid"):
                load_server_specs(path)

    def test_hermes_starts_the_servers_at_the_first_call_and_the_close_stops_them(self):
        hermes = FakeHermesMCP()
        with tempfile.TemporaryDirectory() as root:
            manager = self.manager(root, hermes)
            self.assertEqual(hermes.registered, [])
            catalog = json.loads(manager.list_tools())
            self.assertEqual(catalog, {"servers": {"notes": [
                {"name": "echo", "description": "echo tool", "inputSchema": {"type": "object"}}]}})
            self.assertEqual(manager.call_tool("notes", "echo", '{"value": "a"}'), "ok")
            self.assertEqual(hermes.calls, [("mcp__local_notes__echo", {"value": "a"})])
            self.assertEqual(list(hermes.registered[0]), ["local-notes"])
            self.assertEqual(len(hermes.registered), 1)
            manager.close()
            manager.close()
            self.assertEqual(hermes.shut, [{"local-notes"}])

    def test_undeclared_unavailable_reserved_and_oversize_calls_fail_closed(self):
        with tempfile.TemporaryDirectory() as root:
            manager = self.manager(root, FakeHermesMCP(result="x" * (MAX_RESULT_BYTES + 1)))
            for server, name, arguments, message in (
                    ("other", "echo", "{}", "not configured"), ("notes", "missing", "{}", "not declared"),
                    ("notes", "echo", "[]", "must be an object"), ("notes", "echo", "{", "invalid"),
                    ("notes", "echo", "{}", "byte limit")):
                with self.subTest(name=name, arguments=arguments), self.assertRaisesRegex(LocalMCPError, message):
                    manager.call_tool(server, name, arguments)
        with tempfile.TemporaryDirectory() as root:
            hermes = FakeHermesMCP(connect=False)
            manager = self.manager(root, hermes)
            self.assertEqual(json.loads(manager.list_tools()), {"servers": {}, "unavailable": ["notes"]})
            with self.assertRaisesRegex(LocalMCPError, "unavailable"):
                manager.call_tool("notes", "echo", "{}")
        with tempfile.TemporaryDirectory() as root:
            hermes = FakeHermesMCP()
            manager = self.manager(root, hermes, servers={"notes": {"command": ["a"]}, "x": {"command": ["b"]}},
                                   reserved=("local-notes",))
            catalog = json.loads(manager.list_tools())
            self.assertEqual((sorted(catalog["servers"]), catalog["unavailable"]), (["x"], ["notes"]))
            self.assertEqual([list(servers) for servers in hermes.registered], [["local-x"]])
