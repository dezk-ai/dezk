"""Pinned Hermes runtime configuration installed before importing upstream code."""

import collections
import copy
import hashlib
import importlib
import json
import os
import re
import site
import sys
import time

from . import turn_scope
from .bridge import MODEL_LABEL
# ADR 0230 slice 10: local MCP servers run on Hermes's own MCP client.
from .local_mcp import CONFIG_PATH as MCP_CONFIG_PATH, LocalMCPManager  # noqa: F401  # re-exported for tool_runner
from .protocol import MCP_TOOL_DECLARATIONS, MCP_TOOL_NAMES, ROUTE_PROXY, MCP_APPROVAL_SECONDS, MCP_APPROVAL_WAITING
# ADR 0230 slice 7: Hermes's memory store keeps the budgets the notes had.
from .workspace_notes import NOTES_BUDGET, PROFILE_BUDGET


LOCAL_TOOLSETS = ("terminal", "file", "code_execution", "todo", "skills", "clarify",
                  "project_context", "workspace_notes", "file_undo", "memory")
HOST_TOOLSET = "host"
MCP_TOOLSET = "mcp_local"
PROGRAMMATIC_READ_TOOLSET = "platform_internal"
PROGRAMMATIC_READ_TOOL = "host_read"
LOCAL_TOOL_NAMES = frozenset({
    "clarify", "execute_code", "file_undo", "memory", "patch", "process_manage", "project_context", "read_file",
    "search_files",
    "skill_install", "skill_remove", "skill_view", "skills_list", "skills_search",
    "terminal", "write_file", "todo_list", "workspace_notes",
})
PROHIBITED_TOOLSETS = (
    "web", "search", "x_search", "vision", "video", "image_gen", "video_gen",
    "computer_use", "browser", "browser-cdp", "browser-use", "cronjob", "tts",
    "context_engine", "session_search", "project", "bot_room", "desktop_ui",
    "delegation", "homeassistant", "kanban", "discord", "discord_admin",
    "yuanbao", "feishu_doc", "feishu_drive", "spotify",
)
WORKSPACE_HOME = "/run/workspace/home"
TURN_HEADER = "X-Dezk-Turn"

TOOL_SEARCH_NAMES = frozenset({'tool_search', 'tool_describe', 'tool_call'})
# ADR 0230 slice 7: the notes read stays direct, so tool search never offers it and the
# host always sees it to make its read at the start of a turn.
AMBIENT_LOCAL_TOOLS = frozenset({'file_undo', 'workspace_notes'})


def fixed_config(base_url, defaults, deferred_tools=(), own_note=False):
    """Return the complete upstream defaults with every active integration gate pinned.

    ``own_note`` says the turn names this bot's own note; without one, Hermes's
    memory target ``memory`` is off and only the profile takes writes."""
    config = copy.deepcopy(defaults)
    config["model"] = {
        "provider": "custom", "default": MODEL_LABEL, "base_url": base_url,
        "context_length": 262144,
    }
    config.setdefault("agent", {}).update({
        "api_max_retries": 1, "intent_ack_continuation": False,
        "stall_guards": False, "task_completion_guidance": False,
        "parallel_tool_call_guidance": False, "environment_probe": False,
        "bot_mode_protocol": False, "tool_use_enforcement": False,
        "execution_guidance": False,
    })
    config["compression"] = {"enabled": False}
    config["terminal"] = {
        **config.get("terminal", {}), "backend": "local", "cwd": WORKSPACE_HOME,
        "env_passthrough": [], "home_mode": "real",
    }
    config["code_execution"] = {
        **config.get("code_execution", {}), "mode": "project",
    }
    deferred_tools = tuple(sorted(deferred_tools))
    config.setdefault("tools", {})["tool_search"] = ({
        "enabled": "on", "defer": list(deferred_tools), "listing": "off",
        "search_default_limit": 5, "max_search_limit": 10,
    } if deferred_tools else {"enabled": "off"})
    # Skills may use Hermes's allowlisted dependency installer.
    # The launcher keeps those packages in the persistent workspace store.
    config.setdefault("security", {})["allow_lazy_installs"] = True
    # Guest DNS answers with synthetic private addresses, so Hermes refused every public
    # page in `web_extract`. `fake_ip_ranges` cannot name the IPv6 block, which is a ULA. Hermes's
    # check is an application guard; host egress policy is the boundary for guest networking.
    config["security"]["allow_private_urls"] = True
    config.setdefault("approvals", {})["mode"] = "off"
    config["updates"] = {"check": False}
    config["telemetry"] = {"shared_metrics": {"enabled": False, "send": False}}
    config["plugins"] = {"enabled": [], "disabled": []}
    config["hooks"] = {}
    config["fallback_model"] = None
    # ADR 0080: Hermes's keyless web ring is imported directly, not through
    # plugin discovery; the web toolset stays prohibited, and this is defence in depth.
    config["web"] = {**config.get("web", {}), "keyless_fallback": False, "keyless_rescue": False}
    if isinstance(config.get("curator"), dict):
        config["curator"]["enabled"] = False
    # ADR 0230 slice 7: the built-in store only, no approval queue and no review nudges.
    config["memory"] = {
        **config.get("memory", {}), "memory_enabled": bool(own_note), "user_profile_enabled": True,
        "write_approval": False, "memory_char_limit": NOTES_BUDGET,
        "user_char_limit": PROFILE_BUDGET, "nudge_interval": 0, "provider": "",
    }
    return config


def clear_provider_environment():
    """Remove inherited provider and proxy routing before upstream modules import."""
    exact = {
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        "http_proxy", "https_proxy", "all_proxy", "no_proxy",
        "GOOGLE_APPLICATION_CREDENTIALS", "AWS_PROFILE", "AWS_DEFAULT_PROFILE",
        "AWS_ACCESS_KEY_ID", "DATABASE_URL", "REDIS_URL", "GITHUB_PAT",
        # The bundled plugin tree and security-guidance's switches stay as pinned.
        "HERMES_BUNDLED_PLUGINS", "SECURITY_GUIDANCE_BLOCK", "SECURITY_GUIDANCE_DISABLE",
        # ADR 0080 amendment 2026-10-24: Hermes web backend addresses; their keys end in _KEY or _TOKEN.
        "SEARXNG_URL", "FIRECRAWL_API_URL", "FIRECRAWL_GATEWAY_URL", "TAVILY_BASE_URL", "PERPLEXITY_BASE_URL",
        "TOOL_GATEWAY_DOMAIN", "TOOL_GATEWAY_SCHEME", "TOOL_GATEWAY_URL", "CONNECTOR_GATEWAY_URL",
    }
    suffixes = ("_API_KEY", "_TOKEN", "_SECRET", "_KEY",
                "_PASSWORD", "_PASSWD", "_CREDENTIAL", "_CREDENTIALS", "_AUTH", "_DSN")
    with turn_scope.SURFACE:
        for name in tuple(os.environ):
            if name in exact or name.endswith(suffixes) or name.startswith("PRIVATE_KEY_"):
                os.environ.pop(name, None)
        os.environ["HERMES_DISABLE_LAZY_INSTALLS"] = "1"
        # No plugin discovery: user, project and package plugins are all writable by the workspace.
        os.environ["HERMES_SAFE_MODE"] = "1"
        os.environ["TERMINAL_ENV"] = "local"
        os.environ["TERMINAL_CWD"] = WORKSPACE_HOME


# The frozen configuration of the process, for a read that runs with no turn (ADR 0300 decision 5).
_PROCESS = {}


def turn_config(base_url, deferred_tools=(), bot_memory=None):
    """The frozen configuration of one turn; Hermes reads it through the turn's scope."""
    from hermes_cli.config_defaults import DEFAULT_CONFIG
    return fixed_config(base_url, DEFAULT_CONFIG, deferred_tools, own_note=bot_memory is not None)


def _current_config():
    scope = turn_scope.current()
    return scope.config if scope is not None else _PROCESS['config']


def install_upstream_seams(base_url, deferred_tools=(), bot_memory=None):
    """Freeze config and dotenv reads before run_agent executes its import hook.

    ADR 0300: the seams are installed once for the process and read the turn from its scope,
    because one tool runner serves several turns. The first call fixes the configuration for
    a read with no turn; each call returns the configuration of its own arguments."""
    with turn_scope.SURFACE:
        clear_provider_environment()
        frozen = turn_config(base_url, deferred_tools, bot_memory)
        if 'config' in _PROCESS:
            activate_durable_packages()
            return frozen
        from hermes_cli import config as config_module
        from hermes_cli import env_loader
        pin_ambient_local_tools()

        def load_config():
            return copy.deepcopy(_current_config())

        def load_config_readonly():
            return _current_config()

        def no_dotenv(*_args, **_kwargs):
            return []

        config_module.load_config = load_config
        config_module.load_config_readonly = load_config_readonly
        config_module.read_raw_config = load_config
        config_module.read_raw_config_readonly = load_config_readonly
        config_module.read_user_config_raw = lambda *_args, **_kwargs: {}
        env_loader.load_hermes_dotenv = no_dotenv
        from .clarification import install_clarification_tool
        from .file_undo import install_file_undo_tool
        from .planning import install_planning_tool
        from .project_context import install_project_context_tool
        from .security_guidance import install_security_guidance
        from .skills import install_skills_tools
        from .workspace_notes import install_memory_paths, install_workspace_notes_tool
        install_clarification_tool()
        install_file_undo_tool()
        install_planning_tool()
        install_project_context_tool()
        install_security_guidance()
        install_skills_tools()
        install_workspace_notes_tool()
        install_memory_paths()
        install_programmatic_read_tool()
        close_kernel_stdin()
        hide_kernel_rpc_token()
        activate_durable_packages()
        _PROCESS['config'] = frozen
        return frozen


# The session kernel reads its requests from fd 0, and a cell runs in the
# same process, so `open('/dev/stdin').read()` in bot code waited on that pipe until
# the 300-second tool timeout and could take a later request line. The kernel keeps
# its requests on a duplicate descriptor and gives cells /dev/null, as Hermes's
# terminal tool does (tools/environments/local.py). A duplicate from os.dup is not
# inheritable, so processes a cell starts do not get it either.
KERNEL_PROTOCOL_LOOP = "    for line in sys.stdin:\n"
KERNEL_PROTOCOL_ISOLATED = (
    # The tool stubs take the RPC token from its file before the first cell runs.
    "    try:\n"
    "        import hermes_tools\n"
    "    except Exception:\n"
    "        pass\n"
    "    _requests = os.fdopen(os.dup(0), 'r', encoding='utf-8')\n"
    "    _null = os.open(os.devnull, os.O_RDONLY)\n"
    "    os.dup2(_null, 0)\n"
    "    os.close(_null)\n"
    "    sys.stdin = open(os.devnull, 'r', encoding='utf-8')\n"
    "    for line in _requests:\n")


def close_kernel_stdin():
    """Give execute_code cells an empty standard input."""
    from tools import code_kernel
    source = code_kernel.KERNEL_RUNNER_SOURCE
    if KERNEL_PROTOCOL_ISOLATED in source:
        return
    if source.count(KERNEL_PROTOCOL_LOOP) != 1:
        raise RuntimeError("Pinned Hermes kernel request loop is unavailable.")
    code_kernel.KERNEL_RUNNER_SOURCE = source.replace(KERNEL_PROTOCOL_LOOP, KERNEL_PROTOCOL_ISOLATED)


# Pinned Hermes puts the RPC token of a session kernel in the kernel's environment, and a cell runs in
# that process. A model printed it from `os.environ` into a turn's run history. The kernel gets the token in a
# 0600 file of its own staging folder instead, and the tool stubs read and remove that file at import, before
# the first cell. So the kernel's environment, `/proc/<pid>/environ` and the processes that a cell starts do
# not hold the token. This is an application guard, not a boundary: the cell runs in the process that holds
# the token in memory, and all processes of the agent have one user. The tool runner also replaces each token
# value in a tool result (``without_rpc_tokens``).
RPC_TOKEN_ENV = "HERMES_RPC_TOKEN"
RPC_TOKEN_FILE = ".hermes-rpc-token"
RPC_TOKEN_READ = 'os.environ.get("HERMES_RPC_TOKEN", "")'
RPC_TOKEN_MARK = "[Hermes RPC token]"
RPC_TOKEN_LOADER = (
    "def _hermes_rpc_token():\n"
    "    import os\n"
    f"    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), {RPC_TOKEN_FILE!r})\n"
    "    try:\n"
    "        with open(path, encoding='utf-8') as stream:\n"
    "            token = stream.read()\n"
    "        os.unlink(path)\n"
    "    except OSError:\n"
    "        return ''\n"
    "    return token\n\n\n"
    "_HERMES_RPC_TOKEN = _hermes_rpc_token()\n"
    "del _hermes_rpc_token\n")
_RPC_TOKENS = collections.deque(maxlen=256)


def without_rpc_tokens(text):
    """``text`` with each RPC token of a kernel of this process replaced by a mark.
    An application guard: an encoded or split value is not found."""
    if not isinstance(text, str):
        return text
    for token in tuple(_RPC_TOKENS):
        text = text.replace(token, RPC_TOKEN_MARK)
    return text


def hide_kernel_rpc_token():
    """Give each session kernel its RPC token in a file, not in its environment."""
    from tools import code_execution_env, code_execution_tool
    build = code_execution_env._build_child_env
    if getattr(build, "_platform_token_file", False):
        return
    generate = code_execution_tool.generate_hermes_tools_module

    def _build_child_env(*, rpc_endpoint, rpc_token, tmpdir, child_python):
        child_env = build(rpc_endpoint=rpc_endpoint, rpc_token=rpc_token, tmpdir=tmpdir,
                          child_python=child_python)
        if not rpc_token or child_env.pop(RPC_TOKEN_ENV, None) != rpc_token:
            raise RuntimeError("Pinned Hermes kernel RPC token is unavailable.")
        descriptor = os.open(os.path.join(tmpdir, RPC_TOKEN_FILE),
                             os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(rpc_token)
        _RPC_TOKENS.append(rpc_token)
        return child_env

    def generate_hermes_tools_module(enabled_tools, transport="uds"):
        # The guest runs local kernels only; a remote kernel would read its token from the environment.
        source = generate(enabled_tools, transport=transport)
        if transport != "uds" or source.count(RPC_TOKEN_READ) != 1:
            raise RuntimeError("Pinned Hermes RPC token read is unavailable.")
        return RPC_TOKEN_LOADER + source.replace(RPC_TOKEN_READ, "_HERMES_RPC_TOKEN")

    _build_child_env._platform_token_file = True
    code_execution_env._build_child_env = _build_child_env
    code_execution_tool.generate_hermes_tools_module = generate_hermes_tools_module


def pin_ambient_local_tools():
    """Keep continuity-sensitive local operations on Hermes's direct surface."""
    from toolsets import _HERMES_CORE_TOOLS
    known = set(_HERMES_CORE_TOOLS)
    _HERMES_CORE_TOOLS.extend(sorted(AMBIENT_LOCAL_TOOLS - known))


def set_lazy_install_gate(config, enabled):
    """Set the shared frozen-config gate after Hermes has built its tool surface."""
    if not isinstance(config, dict):
        return
    security = config.get("security")
    if isinstance(security, dict):
        security["allow_lazy_installs"] = bool(enabled)


def activate_durable_packages():
    """Import packages an earlier turn installed (ADR 0090, ADR 0231).

    The worker puts the workspace's durable directory on the import path
    itself; Hermes 0.22.5 removed the function that did it. The directory,
    with its `.pth` files, goes at the end of ``sys.path``, so the sealed
    runtime wins every collision, and a missing or unreadable one leaves the
    guest exactly as it was.
    """
    # The agent's own pip installs under PIP_PREFIX; that folder comes first, so a
    # package that the agent installed again wins over its earlier copy in the target folder.
    stores = [package_site(os.environ.get('PIP_PREFIX', '').strip()),
              os.environ.get('HERMES_LAZY_INSTALL_TARGET', '').strip()]
    for store in stores:
        try:
            if not store or not os.path.isdir(store):
                continue
            # PYTHONPATH named it near the front; move it, and what its .pth files add, to the end.
            sys.path[:] = [entry for entry in sys.path if entry != store]
            before = list(sys.path)
            site.addsitedir(store)
            added = [entry for entry in sys.path if entry not in before]
            sys.path[:] = before + added
            importlib.invalidate_caches()
        except Exception:  # noqa: BLE001  A package store is never a startup dependency.
            pass


def package_site(prefix, version=sys.version_info):
    """The import folder of a pip prefix for this Python, or '' with no prefix."""
    return f'{prefix}/lib/python{version[0]}.{version[1]}/site-packages' if prefix else ''


TURN_MARKER = "platform_turn_marker"
TURN_MARKER_TOOLSET = "platform_turn"


def _no_tool(*_args, **_kwargs):
    raise RuntimeError("This is not a tool.")


def drop_turn_tools(scope_key):
    """Remove the registrations of one turn (ADR 0300).

    One worker serves many turns, and Hermes keeps every registered tool, so a turn's host tools
    live only in the overlay of its scope key, and they go when the turn closes."""
    from tools.registry import registry
    # The turn is bound on this thread, so the toolset is the turn's own; a name absent there is a no-op.
    for name in tuple(registry.get_tool_names_for_toolset(HOST_TOOLSET)):
        registry.deregister(name, scope=scope_key)
    registry.deregister(TURN_MARKER, scope=scope_key)


def register_host_tools(declarations, scope_key):
    """Register the host's guest-called tools as ordinary Hermes tools for this turn.

    Each handler asks the host of the turn that makes the call to run it; the guest never
    executes a host tool itself and never sees a credential. The entries live in the
    overlay of the turn's scope key (ADR 0300), so another turn neither sees nor calls them.
    """
    from tools.registry import registry

    # Hermes keys its cache of tool surfaces by the registry generation, not by session.
    # This marker changes the generation for each turn, so a turn never gets another turn's surface.
    # Its toolset is never enabled, so no surface declares it.
    registry.register(name=TURN_MARKER, toolset=TURN_MARKER_TOOLSET,
                      schema={"name": TURN_MARKER, "description": "", "parameters": {"type": "object", "properties": {}}},
                      handler=_no_tool, scope=scope_key)
    names = []
    for declaration in declarations:
        function = declaration["function"]
        name = function["name"]
        schema = {"name": name, "description": function.get("description", ""),
                  "parameters": copy.deepcopy(function["parameters"])}

        def handler(args, *, _name=name, **_kwargs):
            return turn_scope.required().bridge.call_tool(_name, args)

        # ADR 0080: the host's web_search takes the name of Hermes's own tool,
        # whose `web` toolset stays prohibited. Upstream rejects a cross-toolset
        # shadow, so the prohibited entry is removed first; a name held by any
        # other toolset is a collision and fails closed.
        # The pinned seam check (seams.py) keeps get_entry and deregister present upstream.
        existing = registry.get_entry(name, scope=scope_key)
        if existing is not None and existing.toolset != HOST_TOOLSET:
            if existing.toolset not in PROHIBITED_TOOLSETS:
                raise RuntimeError("A host tool name collides with a guest tool.")
            registry.deregister(name)
        registry.register(name=name, toolset=HOST_TOOLSET, schema=schema, handler=handler,
                          description=function.get("description", ""), scope=scope_key)
        names.append(name)
    return frozenset(names)


SKILL_COPY_TOOL = "copy_skill_files"
SKILL_READ_TOOLS = ("catalog_skills.view", "attached_skills.view")
SKILL_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
SKILL_FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
SHA256 = re.compile(r"[0-9a-f]{64}")
MAX_SKILL_COPY_FILES = 8


def _sha256(path):
    try:
        if os.path.islink(path) or not os.path.isfile(path):
            return None
        with open(path, "rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        return None


def copy_skill_files(call_programmatic_read, args, home=WORKSPACE_HOME):
    """Copy the named files of one skill into a folder of the workspace home, from execute_code.

    Haiku 5.5 did not run a skill's long copy cell unchanged, and ran an older helper.
    `files` maps each file name to the sha256 that the skill's SKILL.md gives. A file whose copy
    already has that hash is not read. Each other file is read in pages through the same selected
    host read as host_read, with its budget and its record. Files are written only when each read
    file has its hash; otherwise nothing is written. This is an application guard for whole files,
    not a security boundary: the agent can write the same folder itself.
    """
    if (not isinstance(args, dict) or set(args) - {"name", "target", "files", "save_as", "tool"}
            or not {"name", "target", "files"} <= set(args)):
        raise RuntimeError("copy_skill_files takes name, target, files, and optionally save_as and tool.")
    name, target, files = args["name"], args["target"], args["files"]
    save_as, tool = args.get("save_as") or {}, args.get("tool") or SKILL_READ_TOOLS[0]
    if type(name) is not str or not SKILL_NAME.fullmatch(name) or tool not in SKILL_READ_TOOLS:
        raise RuntimeError("Use the skill name as the skill read gave it, and catalog_skills.view or attached_skills.view.")
    if (not isinstance(files, dict) or not 0 < len(files) <= MAX_SKILL_COPY_FILES
            or not all(type(item) is str and SKILL_FILE.fullmatch(item) and item != "SKILL.md"
                       and type(digest) is str and SHA256.fullmatch(digest) for item, digest in files.items())):
        raise RuntimeError("files maps each file name of the skill to its sha256, as the skill gives them.")
    if (not isinstance(save_as, dict) or set(save_as) - set(files)
            or not all(type(item) is str and SKILL_FILE.fullmatch(item) for item in save_as.values())
            or len({save_as.get(item, item) for item in files}) != len(files)):
        raise RuntimeError("save_as maps a named file to one plain file name.")
    root = os.path.realpath(home)
    folder = os.path.realpath(target) if type(target) is str and target else ""
    if os.path.commonpath([root, folder or "/"]) != root:
        raise RuntimeError(f"target is a folder in {home}.")
    blobs, current = {}, []
    for item, digest in files.items():
        if _sha256(os.path.join(folder, save_as.get(item, item))) == digest:
            current.append(save_as.get(item, item))
            continue
        parts, offset = [], 0
        while True:
            try:
                page = json.loads(call_programmatic_read(tool, {"name": name, "file_path": item, "offset": offset}))
            except ValueError:
                page = None
            if not isinstance(page, dict) or type(page.get("content")) is not str or page.get("offset") != offset:
                return {"copied": [], "error": f"The skill read refused {item}: {str(page)[:300]}"}
            parts.append(page["content"])
            following = page.get("next_offset")
            if following is None:
                break
            if type(following) is not int or following <= offset:
                return {"copied": [], "error": f"The skill read of {item} did not advance."}
            offset = following
        blob = "".join(parts).encode("utf-8")
        if hashlib.sha256(blob).hexdigest() != digest:
            return {"copied": [], "error": f"{item} does not have the hash that you gave. Read the skill again and use its hashes."}
        blobs[item] = blob
    if blobs:
        os.makedirs(folder, exist_ok=True)
    for item, blob in blobs.items():
        path = os.path.join(folder, save_as.get(item, item))
        with open(path + ".copying", "wb") as stream:
            stream.write(blob)
        os.replace(path + ".copying", path)
    return {"copied": [save_as.get(item, item) for item in blobs], "current": current, "target": folder}


def _programmatic_read(name, arguments):
    return turn_scope.required().bridge.call_programmatic_read(name, arguments)


def install_programmatic_read_tool():
    """Add one hidden Hermes RPC helper for selected host reads inside execute_code.

    The helper is absent from the model's top-level tool surface.
    The execute_code schema describes it, and the sandbox RPC still applies its
    authenticated socket token and its own per-cell call budget.
    A read goes to the host of the turn whose cell makes it (ADR 0300).
    """
    from tools.registry import registry
    from tools import code_execution_tool
    call_programmatic_read = _programmatic_read

    def host_read(args, **_kwargs):
        if (not isinstance(args, dict)
                or set(args) != {"name", "arguments"}
                or not isinstance(args.get("name"), str)
                or not isinstance(args.get("arguments"), dict)):
            raise RuntimeError("Programmatic host read is unavailable or invalid.")
        return call_programmatic_read(args["name"], args["arguments"])

    registry.register(
        name=PROGRAMMATIC_READ_TOOL, toolset=PROGRAMMATIC_READ_TOOLSET,
        schema={"name": PROGRAMMATIC_READ_TOOL, "description": "Internal host read bridge.",
                "parameters": {"type": "object", "properties": {},
                               "additionalProperties": False}},
        handler=host_read, description="Internal host read bridge.")
    registry.register(
        name=SKILL_COPY_TOOL, toolset=PROGRAMMATIC_READ_TOOLSET,
        schema={"name": SKILL_COPY_TOOL, "description": "Internal skill file copy.",
                "parameters": {"type": "object", "properties": {},
                               "additionalProperties": False}},
        handler=lambda args, **_kwargs: json.dumps(copy_skill_files(call_programmatic_read, args)),
        description="Internal skill file copy.")
    code_execution_tool.SANDBOX_ALLOWED_TOOLS = frozenset(
        set(code_execution_tool.SANDBOX_ALLOWED_TOOLS) | {PROGRAMMATIC_READ_TOOL, SKILL_COPY_TOOL})
    code_execution_tool._TOOL_STUBS[PROGRAMMATIC_READ_TOOL] = (
        "name: str, arguments: dict",
        '"""Call one selected read-only host tool. Returns its decoded JSON result."""',
        '{"name": name, "arguments": arguments}',
    )
    # One short call copies a skill's helper files, in place of a long cell the model retyped.
    code_execution_tool._TOOL_STUBS[SKILL_COPY_TOOL] = (
        "name: str, target: str, files: dict, save_as: dict = None, tool: str = None",
        '"""Copy a skill\'s files {name: sha256} into target, all or none. Returns {copied, current, target} or {copied: [], error}."""',
        '{"name": name, "target": target, "files": files, "save_as": save_as, "tool": tool}',
    )
    entry = registry.get_entry("execute_code")
    if entry is None:
        raise RuntimeError("Pinned Hermes execute_code registration is unavailable.")
    if getattr(entry.handler, "_platform_programmatic_reads", False):
        return
    original = entry.handler

    def execute_code(args, **kwargs):
        enabled = set(kwargs.get("enabled_tools") or ())
        kwargs["enabled_tools"] = sorted(enabled | {PROGRAMMATIC_READ_TOOL, SKILL_COPY_TOOL})
        return original(args, **kwargs)

    execute_code._platform_programmatic_reads = True
    registry.register(
        name=entry.name, toolset=entry.toolset, schema=entry.schema,
        handler=execute_code, check_fn=entry.check_fn, requires_env=entry.requires_env,
        is_async=entry.is_async, description=entry.description, emoji=entry.emoji,
        max_result_size_chars=entry.max_result_size_chars,
        dynamic_schema_overrides=entry.dynamic_schema_overrides)


def register_mcp_tools():
    """Register the fixed local MCP discovery and call tools; each call uses the manager of its turn.

    ADR 0230 slice 10: their handlers use Hermes's own MCP client, which starts the
    configured servers at the first call; Hermes's own tools of those servers stay off the
    model's surface, because their toolsets are never enabled."""
    from tools.registry import registry

    def list_tools(args, **_kwargs):
        if args != {}:
            raise RuntimeError("Local MCP discovery arguments changed.")
        return turn_scope.required().mcp_manager.list_tools()

    def call_tool(args, **_kwargs):
        if not isinstance(args, dict):
            raise RuntimeError("Local MCP call arguments changed.")
        return turn_scope.required().mcp_manager.call_tool(**args)

    handlers = {
        "mcp_list_tools": list_tools,
        "mcp_call_tool": call_tool,
    }
    for declaration in MCP_TOOL_DECLARATIONS:
        function = declaration["function"]
        registry.register(
            name=function["name"],
            toolset=MCP_TOOLSET,
            schema={
                "name": function["name"],
                "description": function.get("description", ""),
                "parameters": copy.deepcopy(function["parameters"]),
            },
            handler=handlers[function["name"]],
            description=function.get("description", ""),
        )
    return MCP_TOOL_NAMES


def _is_interrupted():
    try:
        from tools.interrupt import is_interrupted
        return bool(is_interrupted())
    except (ImportError, AttributeError):
        return False


def _wait_for_mcp_approval(handler):
    """Keep one guest tool call alive while its exact proxy proposal waits.

    Repeat no provider error or uncertain outcome. The host rechecks the live
    dispatch and sends an approved proposal at most once.
    """
    def call(args, **kwargs):
        frozen = copy.deepcopy(args)
        deadline = time.monotonic() + MCP_APPROVAL_SECONDS
        canceled = json.dumps({"error": "Tool call canceled while waiting for approval."})
        while True:
            if _is_interrupted():
                return canceled
            result = handler(copy.deepcopy(frozen), **kwargs)
            try:
                value = json.loads(result) if isinstance(result, str) else None
            except ValueError:
                value = None
            if value != {"result": MCP_APPROVAL_WAITING}:
                return result
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return json.dumps({"error": "Approval wait ended. Check the approval result before trying again."})
            wait_left = min(3, remaining)
            while wait_left > 0:
                if _is_interrupted():
                    return canceled
                step = min(0.25, wait_left)
                time.sleep(step)
                wait_left -= step
    return call


def register_proxy_mcp(labels, turn_name=None):
    """ADR 0230: connect Hermes's own MCP client to each registered server
    through the host route proxy, which holds the credential, and register its tools.

    Called inside the admitted turn, because the proxy answers only the current dispatch.
    A server that does not connect registers no tools; the turn goes on without them.
    Only the server's own tools register: the resource and prompt utilities use methods
    the proxy refuses. Returns the registered tool names.
    """
    from tools.mcp_tool_discovery import register_mcp_servers
    from tools.registry import registry
    # ADR 0300 decision 6: each turn's own connection names its turn to the route proxy.
    named = {"headers": {TURN_HEADER: turn_name}} if turn_name is not None else {}
    register_mcp_servers({label: {"url": f"{ROUTE_PROXY}/mcp/{label}", "connect_timeout": 30, "timeout": 120,
                                  "tools": {"resources": False, "prompts": False}, **named}
                          for label in labels})
    names = frozenset(name for label in labels for name in registry.get_tool_names_for_toolset(f"mcp-{label}"))
    for name in names:
        entry = registry.get_entry(name)
        if entry is None or entry.is_async:
            raise RuntimeError("Pinned Hermes MCP registration changed.")
        registry.register(
            name=entry.name, toolset=entry.toolset, schema=entry.schema,
            handler=_wait_for_mcp_approval(entry.handler), check_fn=entry.check_fn, requires_env=entry.requires_env,
            is_async=entry.is_async, description=entry.description, emoji=entry.emoji,
            max_result_size_chars=entry.max_result_size_chars,
            dynamic_schema_overrides=entry.dynamic_schema_overrides)
    return names


def close_mcp_servers(names, scope_key):
    """Close this turn's MCP connections. Hermes keys each connection by the session scope that
    connected it (ADR 0300), so another turn's connections to the same servers stay open."""
    from tools.mcp_tool_lifecycle import shutdown_mcp_servers
    if names:
        shutdown_mcp_servers(scope=scope_key, names=set(names))


def close_proxy_mcp(labels, scope_key):
    """Close this turn's proxy MCP connections; the next turn connects again in its own dispatch."""
    close_mcp_servers(labels, scope_key)


# ADR 0300: several turns can pin one plugin tool; the last of them unpins it.
PINNED_PLUGIN_TOOLS = turn_scope.Shared()


def pin_plugin_tools(names):
    """Keep a turn's company plugin tools direct; returns the names this turn holds."""
    if not names:
        return []
    from toolsets import _HERMES_CORE_TOOLS
    # A name that Hermes itself keeps direct is not this turn's to pin or to unpin.
    native = set(_HERMES_CORE_TOOLS) - PINNED_PLUGIN_TOOLS.held()
    held = sorted(set(names) - native)
    first = PINNED_PLUGIN_TOOLS.hold(held)
    _HERMES_CORE_TOOLS.extend(name for name in first if name not in _HERMES_CORE_TOOLS)
    return held


def unpin_plugin_tools(names):
    if not names:
        return
    from toolsets import _HERMES_CORE_TOOLS
    for name in PINNED_PLUGIN_TOOLS.release(names):
        while name in _HERMES_CORE_TOOLS:
            _HERMES_CORE_TOOLS.remove(name)
