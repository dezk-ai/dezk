"""The tool table of a turn before its computer starts (ADR 0243, slice 6).

`guest/hermes/tool_catalog_export.py` writes one local table per image.
The host adds the catalog bridge, so a schema 2 turn has the table a guest would send.
This is an application guard: at the first guest call `tool.catalog` must match, or the turn fails.
A table for an image that has no file is None, and that turn starts its computer as before.
A web search call still starts the computer, because Hermes runs that tool in the guest.
"""
import json
from pathlib import Path

from guest.hermes.catalog import BRIDGE_BY_NAME
from guest.hermes.protocol import proxy_mcp_stub
from guest.hermes.tool_frames import build_tool_catalog, validate_tool_catalog

# The tables of the Community roots. An extension gives the tables of its own roots (the providers part image_roots,
# docs/editions.md).
DIRECTORY = Path(__file__).with_name('image_tool_catalogs')


def _directories():
    from .extensions import provided
    roots = provided('image_roots')
    return (DIRECTORY,) if roots is None else (DIRECTORY, roots.TOOL_CATALOGS)


def turn_tool_catalog(root_sha, *, proxy_tools=()):
    """The validated `tool.catalog` frame of a schema 2 turn on this image, or None.

    ``proxy_tools`` are the Hermes names of the MCP tools that a guest reaches. They are
    closed stubs, so the image does not change them. They follow the bridge, sorted, as in
    a guest. The broker admits an MCP call through the catalog bridge only for a stub in
    the turn's table.
    """
    local = None
    for directory in _directories():
        try:
            local = json.loads((directory / f'{root_sha}.json').read_text(encoding='utf-8'))
            break
        except FileNotFoundError:
            continue
    if local is None:
        return None
    return validate_tool_catalog(build_tool_catalog(
        [*local, *BRIDGE_BY_NAME.values(), *(proxy_mcp_stub(name) for name in sorted(set(proxy_tools)))]))


def room_tool_catalog():
    """The validated `tool.catalog` frame of a room turn. A room's computer is text-only, so it
    declares only the catalog bridge, and the host adds every tool that a room turn uses."""
    return validate_tool_catalog(build_tool_catalog(list(BRIDGE_BY_NAME.values())))


# Hermes adds these two only when the member's own workspace configures an MCP server.
LOCAL_MCP_TOOLS = frozenset({'mcp_list_tools', 'mcp_call_tool'})


def table_difference(host, guest):
    """The tool names that two tables disagree on. It holds no schema text."""
    ours = {tool['function']['name']: tool for tool in host}
    theirs = {tool['function']['name']: tool for tool in guest}
    return {'only_host': sorted(set(ours) - set(theirs)), 'only_guest': sorted(set(theirs) - set(ours)),
            'changed': sorted(name for name in set(ours) & set(theirs) if ours[name] != theirs[name])}


def image_tools(tools):
    """The part of a table that the image fixes: every tool that is not a per-turn stub.

    ADR 0243 section 3: this part must match at the first guest call. A per-turn stub
    that differs only fails its own later call. The member's own local MCP tools depend
    on a workspace file, so they are outside this part too.
    """
    return [tool for tool in tools if tool['function']['name'] not in LOCAL_MCP_TOOLS
            and tool != proxy_mcp_stub(tool['function']['name'])]
