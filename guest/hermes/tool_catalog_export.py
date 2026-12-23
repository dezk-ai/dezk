"""Print the local tool table of this image (ADR 0243, slice 6).

The host keeps this table per image, so a turn can have its tool schemas before a computer starts.
Run this inside the image, with the Hermes environment of a guest.
It does not start a model, a tool or a network connection.
Company plugins, MCP servers and web search are per-turn surfaces, so this table does not hold them.
"""
import importlib
import json
import sys
from types import SimpleNamespace

from .tool_runner import HermesTools
from .worker import UNUSED_MODEL_URL

try:
    _overlay = (importlib.import_module('.hermes_overlay', __package__) if __package__
                else importlib.import_module('hermes_overlay'))
except ModuleNotFoundError as exc:
    if exc.name != (f'{__package__}.hermes_overlay' if __package__ else 'hermes_overlay'):
        raise
    _overlay = None


def local_runner(host_tools=()):
    """The Hermes side of a turn with no company plugin or MCP server."""
    def unused(*_args, **_kwargs):
        raise RuntimeError('The export runs no tool.')
    bridge = SimpleNamespace(
        turn={}, host_tools=list(host_tools), plugin_tools=(), plugin_files=(),
        call_programmatic_read=unused, call_tool=unused,
        plugins_loaded=lambda _company: None, proxy_mcp_loaded=lambda _names: None)
    if _overlay is not None:
        _overlay.prepare_export_bridge(bridge, unused)
    return HermesTools(UNUSED_MODEL_URL, bridge, mcp_config='/nonexistent', local_tools=True)


def local_tools():
    return local_runner().declarations()


if __name__ == '__main__':
    json.dump(local_tools(), sys.stdout, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
