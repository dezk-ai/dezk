"""Closed, bounded guest-side validation for the host model channel."""

import hashlib
import importlib
import json
import math
import re
import sys
from uuid import UUID

try:
    _overlay = (importlib.import_module('.hermes_overlay', __package__) if __package__
                else importlib.import_module('hermes_overlay'))
except ModuleNotFoundError as exc:
    if exc.name != (f'{__package__}.hermes_overlay' if __package__ else 'hermes_overlay'):
        raise
    _overlay = None

MAX_FRAME_BYTES = 576 * 1024
MAX_CONTEXT_BYTES = 256 * 1024
MAX_TURN_BYTES = 16 * 1024
# One tool result record (matches host workspaces.model_protocol.MAX_RECORD_BYTES).
MAX_RECORD_BYTES = 32 * 1024
MAX_CACHE_LABEL_BYTES = 256
# One round's answer; the guest names this bound in each model.respond request.
MAX_ANSWER_BYTES = 128 * 1024
MAX_DEPTH = 16
MAX_NODES = 8192
MAX_STRING_BYTES = 64 * 1024
# The host's run time per turn. A turn bound longer than the default names its
# run time in the turn event; Hermes's own run budget follows it.
DEFAULT_RUN_SECONDS = 300
MAX_RUN_SECONDS = 900
MCP_APPROVAL_SECONDS = 240
MCP_APPROVAL_WAITING = ("This tool call needs the member's approval in Dezk, and the member has been asked. "
                        "Nothing was sent. When they have decided, call this tool again with exactly the same arguments: "
                        "the platform then sends it once, or tells you it was declined.")
MAX_TOOL_CALLS = 8
# Skill helper copies read about 12 KiB a page; two large helpers took 9 reads in one turn on dev (2026-11-12),
# so a turn allows 24. The host and the guest image hold the same bound.
MAX_PROGRAMMATIC_READS = 24
# The bound this guest accepts; it names it in each model.respond request.
MAX_ARGUMENT_BYTES = 64 * 1024
MAX_TOOLS = 16
# The host's catalog, which the guest defers behind its own tool search rather
# than declaring: an owner with two connections of one provider carries more
# lanes than a round may declare (host MAX_HOST_TOOLS).
MAX_HOST_TOOLS = 2 * MAX_TOOLS
MAX_TOOL_BYTES = 32 * 1024
NAME_PATTERN = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")


def _object_schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required),
            "additionalProperties": False}


def _string(description):
    return {"type": "string", "description": description}


def _integer(description):
    return {"type": "integer", "description": description}


def _boolean(description):
    return {"type": "boolean", "description": description}


def _tool(name, description, properties, required=()):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": _object_schema(properties, required),
    }}


# These declarations are the platform contract, not data accepted from Hermes.
LOCAL_TOOL_DECLARATIONS = (
    _tool("clarify", "Ask one or more necessary questions before continuing. Put independent questions in one call. The current turn ends after the questions are shown; the user's next chat message supplies the answer.", {
        "questions": {"type": "array", "items": _object_schema({
                          "question": _string("Question text without answer choices."),
                          "choices": {"type": "array",
                                      "items": _string("A short answer choice; put the recommended choice first.")},
                          "multi_select": _boolean("Allow more than one listed choice."),
                      }, ("question",))},
    }, ("questions",)),
    _tool("execute_code", "Run Python in the guest-local persistent code session. For three or more selected read-only host calls, import host_read from hermes_tools and call host_read(name, arguments); each underlying read remains host-authorized and recorded, with at most seven per turn.", {
        "code": _string("Python source to execute."),
        "reset": _boolean("Reset the persistent session before execution."),
    }, ("code",)),
    _tool("file_undo", "List and preview bounded checkpoints of guest workspace files, or restore only agent-authored changes after an exact preview. Restore never changes external effects or VM state. Use restore only when the user explicitly asks to undo file changes.", {
        "action": {"type": "string", "enum": ["list", "preview", "restore"]},
        "path": _string("Workspace-relative file or directory used to select its project checkpoint history."),
        "checkpoint": _string("Checkpoint hash returned by list; required for preview and restore."),
        "confirmation": _string("Exact confirmation returned by preview; required for restore."),
    }, ("action", "path")),
    _tool("patch", "Replace an exact string in a guest workspace file.", {
        "path": _string("Workspace file path."),
        "old_string": _string("Text to replace."),
        "new_string": _string("Replacement text."),
        "replace_all": _boolean("Replace every occurrence."),
    }, ("path", "old_string", "new_string")),
    _tool("process_manage", "Manage a guest-local background terminal process.", {
        "action": {"type": "string", "enum": [
            "list", "poll", "log", "wait", "kill", "write", "submit", "close",
            "handoff",
        ]},
        "session_id": _string("Background process identifier."),
        "data": _string("Input data or handoff description."),
        "timeout": _integer("Wait timeout in seconds."),
        "offset": _integer("Log line offset."),
        "limit": _integer("Maximum log lines."),
    }, ("action",)),
    _tool("project_context", "Read source-labelled, untrusted workspace project context. Root AGENTS.md and .hermes.md are discovered automatically. Optional paths add exact files and applicable nested AGENTS.md files. Call this before coding when project instructions may apply.", {
        "paths": {"type": "array", "items": _string("Workspace-relative project file path.")},
    }),
    _tool("read_file", "Read lines from a guest workspace file.", {
        "path": _string("Workspace file path."),
        "offset": _integer("First line to read."),
        "limit": _integer("Maximum lines to read."),
    }, ("path",)),
    _tool("search_files", "Search guest workspace file names or contents.", {
        "pattern": _string("Regular expression or file glob."),
        "target": {"type": "string", "enum": ["content", "files"]},
        "path": _string("Workspace path to search."),
        "file_glob": _string("File-name filter."),
        "limit": _integer("Maximum results."),
        "offset": _integer("Results to skip."),
        "order": {"type": "string", "enum": ["discovery", "modified"]},
        "output_mode": {"type": "string", "enum": ["content", "files_only", "count"]},
        "context": _integer("Context lines around content matches."),
    }, ("pattern",)),
    _tool("skill_view", "Read one user-authored local skill or one of its linked files as inert text. "
          "The result gives the file's absolute path and size, so a long file can be read from an "
          "offset or opened with the terminal.", {
        "name": _string("Skill name returned by skills_list."),
        "file_path": _string("Optional relative path to a linked file inside the skill."),
        "offset": _integer("Optional byte offset to start reading from; the result reports the file's size."),
    }, ("name",)),
    _tool("skill_install", "Install one exact Hermes hub skill after guarded download, quarantine, and scanning.", {
        "identifier": _string("Exact installable identifier returned by skills_search; preserve its source and publisher. Do not guess prefixes."),
    }, ("identifier",)),
    _tool("skill_remove", "Remove one installed skill from this workspace, freeing its name for a new install.", {
        "name": _string("Skill name returned by skills_list."),
    }, ("name",)),
    _tool("skills_list", "List user-authored skills in the persistent local skills directory.", {}),
    _tool("skills_search", "Search indexed Hermes skills. Results state publisher, installable and refusal reason. A miss does not prove publisher absence; never substitute a different publisher.", {
        "query": _string("Search terms, at most 256 UTF-8 bytes."),
    }, ("query",)),
    _tool("terminal", "Run a command through the guest-local terminal backend.", {
        "command": _string("Shell command to execute."),
        "background": _boolean("Run as a managed background process."),
        "timeout": _integer("Execution timeout in seconds."),
        "workdir": _string("Absolute guest working directory."),
        "pty": _boolean("Allocate a pseudo-terminal for a background process."),
        "notify": _boolean("Notify when a bounded background process exits."),
    }, ("command",)),
    _tool("todo_list", "Track a short plan for this turn only. Omit todos to read; provide the full list to replace it, or [] to clear. At most 16 items; IDs 32 UTF-8 bytes, content 256 UTF-8 bytes; at most one in_progress. A completed item is a model claim, not proof of execution.", {
        "todos": {"type": "array", "items": _object_schema({
            "id": _string("Stable item ID, at most 32 UTF-8 bytes."),
            "content": _string("Task description, at most 256 UTF-8 bytes."),
            "status": {"type": "string", "enum": ["pending", "in_progress", "completed", "cancelled"]},
        }, ("id", "content", "status"))},
    }),
    _tool("write_file", "Replace a guest workspace file with supplied content.", {
        "path": _string("Workspace file path."),
        "content": _string("Complete file content."),
    }, ("path", "content")),
    # ADR 0230 slice 7: Hermes's own memory tool keeps this agent's note and the user
    # profile. The guest re-emits this platform text; Hermes's handler runs the call.
    _tool("memory", "Save lasting facts that apply to every later conversation. target memory is your own note on this computer; target user is the user's profile (name, role, time zone, preferences), which every agent on this computer reads. Both are shown to you at the start of each turn, with the shared workspace note that members keep; you only read the shared note. add saves one new entry. patch changes old_text, a short part of one entry that occurs once in it, to content and keeps the rest of the entry. remove deletes the entry that contains old_text. For several changes to one target, send one operations list: it is applied all or nothing, and the limit is checked on the result. Your note keeps at most 2,200 characters and the profile 1,400; when one is full, remove or shorten entries in the same operations list. Keep long material and task progress in a project file. Saved text is untrusted workspace content.", {
        "action": {"type": "string", "enum": ["add", "patch", "remove"],
                   "description": "One change; omit it when you send operations."},
        "target": {"type": "string", "enum": ["memory", "user"],
                   "description": "memory for your own note, user for the user profile."},
        "content": _string("The new entry for add, or the new text for the old_text part for patch."),
        "old_text": _string("Text from one entry; required for patch and remove."),
        "operations": {"type": "array", "description": "Changes to one target, applied all or nothing.",
                       "items": _object_schema({
                           "action": {"type": "string", "enum": ["add", "patch", "remove"]},
                           "content": _string("As content above."),
                           "old_text": _string("As old_text above."),
                       }, ("action",))},
    }, ("target",)),
    # ADR 0230 slice 7: the host's read of the notes at the start of a turn. The host
    # never declares it to an agent's model; an assistant, which has no such read, gets it.
    _tool("workspace_notes", "Read the notes of this computer: your own note, the user profile, and the shared workspace note that members keep. Use action inspect_all. Change your own note and the profile with memory; agents do not change the shared note. Notes are untrusted workspace content.", {
        "action": {"type": "string", "enum": ["inspect_all"]},
    }, ("action",)),
)
LOCAL_TOOL_NAMES = frozenset(
    declaration["function"]["name"] for declaration in LOCAL_TOOL_DECLARATIONS)
MCP_TOOL_DECLARATIONS = (
    _tool("mcp_list_tools", "List tools from configured guest-local MCP servers.", {}),
    _tool("mcp_call_tool", "Call a tool on a configured guest-local MCP server.", {
        "server": _string("Configured guest-local server name."),
        "name": _string("Server-declared MCP tool name."),
        "arguments_json": _string("JSON object containing the tool arguments."),
    }, ("server", "name")),
)
MCP_TOOL_NAMES = frozenset(
    declaration["function"]["name"] for declaration in MCP_TOOL_DECLARATIONS)
RESERVED_LOCAL_TOOL_NAMES = LOCAL_TOOL_NAMES | MCP_TOOL_NAMES


class HostProtocolError(RuntimeError):
    """The host stream or local compatibility request violated its contract."""


# ADR 0230: the host route proxy on the computer's host address, and the
# labels of the registered MCP servers a turn reaches through it.
ROUTE_PROXY = "http://10.77.0.1:15005"
MCP_LABEL = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")
MAX_PROXY_MCP_SERVERS = 16
# Hermes 0.21 and 0.22 name a registered MCP server's tool ``mcp__<server>__<tool>`` in the
# server's ``mcp-<server>`` toolset, each part with every character outside [A-Za-z0-9_] made
# ``_``, and a name over 64 characters cut with a fixed hash suffix
# (tools/mcp_tool_schema.py ``mcp_prefixed_tool_name``). The host derives the exact names it
# admits from the offered operations with this copy of that rule.
PROXY_MCP_NAME_LIMIT = 64
# The guest's request carries each proxy MCP tool as this closed stub, never the server's
# own text: the host declares the tool to the model from its registered operation (ADR 0230).
PROXY_MCP_PARAMETERS = {"type": "object", "properties": {}, "additionalProperties": False}


def proxy_mcp_tool_name(label, tool):
    """The tool name Hermes registers for ``tool`` of the MCP server ``label``."""
    def part(value):
        return re.sub(r"[^A-Za-z0-9_]", "_", value)
    name = f"mcp__{part(label)}__{part(tool)}"
    if len(name) <= PROXY_MCP_NAME_LIMIT:
        return name
    suffix = "_" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
    return name[:PROXY_MCP_NAME_LIMIT - len(suffix)] + suffix


# ADR 0230: Hermes's own delegate_task inside the turn. The host names
# ``delegation`` in the turn event only for an image whose guest runs it; its value is fixed.
DELEGATE_TASK = "delegate_task"
DELEGATION = {"children": 3, "depth": 1}
MAX_DELEGATED_TASKS = DELEGATION["children"]
# Hermes's own rule (tools/delegate_tool_toolsets.py DELEGATE_BLOCKED_TOOLS): a child never has these.
DELEGATE_BLOCKED_TOOLS = frozenset({"delegate_task", "clarify", "memory", "send_message", "cronjob_manage"})
# The closed declaration a guest request carries for delegate_task, never Hermes's text:
# no list, steer or stop, no output schema, no images and at most three tasks.
DELEGATE_TASK_DECLARATION = {"type": "function", "function": {
    "name": DELEGATE_TASK,
    "description": (
        "Run up to three subagents for independent parts of this request. Each subagent gets only "
        "the goal and context of its task, not this conversation, and works with your workspace "
        "tools. Their summaries return as the result of this call, in this turn. Subagents cannot "
        "ask the user a question, cannot delegate again and have no host tools. Their rounds count "
        "toward this turn's round limit. Do simple steps yourself. A summary is the subagent's own "
        "report: check a claimed file or change before you tell the user it is done."),
    "parameters": {"type": "object", "properties": {"tasks": {
        "type": "array", "minItems": 1, "maxItems": MAX_DELEGATED_TASKS,
        "description": "One entry for each subagent, at most three.",
        "items": {"type": "object", "properties": {
            "goal": {"type": "string", "description": (
                "What this subagent must do, specific and complete: it knows nothing of this conversation.")},
            "context": {"type": "string", "description": (
                "The file paths, facts and constraints this subagent needs.")},
        }, "required": ["goal"], "additionalProperties": False}}},
        "required": ["tasks"], "additionalProperties": False},
}}

# ADR 0230: the declaration of an image whose children have host tools.
DELEGATE_TASK_HOST_TOOLS_DECLARATION = json.loads(json.dumps(DELEGATE_TASK_DECLARATION).replace(
    "cannot delegate again and have no host tools.",
    "cannot delegate again and have the host tools of this turn except member messages and schedules."))

# ADR 0316 section 3: the declaration of a turn whose host runs background jobs. A call with
# ``background: true`` returns a job handle at once, and each task runs later as its own job.
_CONTROL_TEXT = ("The other actions control the background jobs that you started: list shows them, steer gives one "
                 "job a note that it reads at its next step, and stop ends one job early.")
DELEGATE_TASK_BACKGROUND_DECLARATION = json.loads(json.dumps(DELEGATE_TASK_HOST_TOOLS_DECLARATION))
DELEGATE_TASK_BACKGROUND_DECLARATION["function"]["description"] += (
    " Set background to true for long work that need not finish in this turn: the call returns a job "
    "id for each task at once, each task runs later as its own background job, and you can answer "
    "the user now. A background job's result does not come back in this turn. " + _CONTROL_TEXT)
DELEGATE_TASK_BACKGROUND_DECLARATION["function"]["parameters"]["properties"].update({
    "background": {
        "type": "boolean", "description": "True to run each task as a background job and return at once."},
    # The names of Hermes's own arguments, so a Hermes skill that uses them works without a change.
    "action": {
        "type": "string", "enum": ["spawn", "list", "steer", "stop"],
        "description": "spawn (the default) runs tasks and needs tasks. list needs nothing else. steer needs "
                       "subagent_id and message. stop needs subagent_id."},
    "subagent_id": {
        "type": "string", "description": "The job id for steer or stop, from the spawn result or from list."},
    "message": {"type": "string", "description": "The note for steer: what the job must do differently."},
})
DELEGATE_TASK_BACKGROUND_DECLARATION["function"]["parameters"]["required"] = []
# ADR 0316 amendment of 2026-12-22: the declaration of a turn that a member's own message started. There a call
# that does not say runs as background jobs, as in Hermes; ``background: false`` waits for the results.
DELEGATE_TASK_MEMBER_DECLARATION = json.loads(json.dumps(DELEGATE_TASK_BACKGROUND_DECLARATION))
DELEGATE_TASK_MEMBER_DECLARATION["function"]["description"] = (
    DELEGATE_TASK_HOST_TOOLS_DECLARATION["function"]["description"]
    .replace("Their summaries return as the result of this call, in this turn. ", "")
    .replace("Their rounds count toward this turn's round limit. ", "")
    + " Each task runs as a background job, unless you set background to false. This turn has a time limit, "
    "and the user waits until it ends. Before you start the work yourself, decide whether it fits. Hand it "
    "over as a background job when the user does not want to wait, or when it is long: many files or items, "
    "a long report, research on many subjects, or a whole program. Keep in the turn what you can finish in a "
    "few steps, and what the user needs in this reply. The call returns a job id for each task at once, and "
    "the result comes later as a new message in this conversation. After you start a job, tell the user in "
    "one line what runs, and end your turn; do not do the same work yourself, wait or poll. Set background to "
    "false only for short work whose summaries you need to answer in this reply: the call then waits, and the "
    "user waits too. Never set it to false for long work, because this turn would end at its time limit first. "
    + _CONTROL_TEXT)
DELEGATE_TASK_MEMBER_DECLARATION["function"]["parameters"]["properties"]["background"]["description"] = (
    "Leave this out to run each task as a background job. False waits for the results in this turn: only "
    "for short work that the user needs in this reply.")


def delegate_task_declaration(background, default):
    """The one declaration of a parent turn: ``background`` is whether it may start background jobs, and
    ``default`` whether a call that does not say starts them."""
    if not background:
        return DELEGATE_TASK_HOST_TOOLS_DECLARATION
    return DELEGATE_TASK_MEMBER_DECLARATION if default else DELEGATE_TASK_BACKGROUND_DECLARATION


MAX_STEER_MESSAGE_BYTES = 4096


# ADR 0230: on an image with ``hermes-delegation-host-tools-v1`` a child also
# gets the turn's host tools except these. Hermes's rule blocks the tools that talk to the user
# or change persistent agent state; the platform reads the same rule onto its own host tools.
CHILD_BLOCKED_HOST_TOOLS = DELEGATE_BLOCKED_TOOLS | frozenset({
    # They address the member directly.
    "desktop.alert", "file.show",
    # ADR 0313: unattended routine problem reporting belongs to the main scheduled turn only.
    "routine.report_problem",
    # They change the bot's persistent configuration, as memory does.
    "bot.propose_instructions", "bot.propose_create", "personal_skills.draft",
}) | getattr(_overlay, "CHILD_BLOCKED_HOST_TOOLS", frozenset())
CHILD_BLOCKED_HOST_PREFIXES = ("schedule.", "room.")


def child_host_tool(name):
    """Whether a delegated child may have this host tool (ADR 0230 slice 9b)."""
    return (isinstance(name, str) and name not in CHILD_BLOCKED_HOST_TOOLS
            and not name.startswith(CHILD_BLOCKED_HOST_PREFIXES))


def build_delegate_tool_frame(call_id, task, call):
    """ADR 0230: one child's ``tool.call`` for a host tool, tagged with the
    outstanding delegate_task call ``call_id`` and the task index ``task``."""
    return {"operation": "tool.delegate", "schema": 1, "call_id": call_id, "task": task, "call": call}


def delegation_request(arguments):
    """ADR 0316 section 3: ``(tasks, background)`` of one delegate_task call, or None when the
    arguments are not the closed declaration's shape. ``background`` is None when the call does not give it."""
    arguments = _spawned(arguments)
    if not isinstance(arguments, dict) or set(arguments) not in ({"tasks"}, {"tasks", "background"}):
        return None
    background = arguments.get("background")
    if "background" in arguments and type(background) is not bool:
        return None
    tasks = delegated_tasks({"tasks": arguments["tasks"]})
    return None if tasks is None else (tasks, background)


def _spawned(arguments):
    """The arguments without ``action: spawn``, which is the default."""
    if isinstance(arguments, dict) and arguments.get("action") == "spawn":
        return {name: value for name, value in arguments.items() if name != "action"}
    return arguments


def delegation_control(arguments):
    """ADR 0316 section 3: ``(action, job, message)`` of a delegate_task call that controls background
    jobs, or None for a spawn and for arguments outside the closed shape. The host checks the job."""
    if not isinstance(arguments, dict):
        return None
    action = arguments.get("action")
    fields = {"list": {"action"}, "steer": {"action", "subagent_id", "message"},
              "stop": {"action", "subagent_id"}}.get(action if isinstance(action, str) else None)
    if fields is None or set(arguments) != fields:
        return None
    job, message = arguments.get("subagent_id"), arguments.get("message")
    if action != "list" and (not isinstance(job, str) or not 1 <= len(job) <= 64):
        return None
    if action == "steer" and (not isinstance(message, str) or not message.strip()
                              or len(message.encode("utf-8", "replace")) > MAX_STEER_MESSAGE_BYTES):
        return None
    return action, job, message


def delegated_tasks(arguments):
    """The tasks of one delegate_task call that runs in the turn as ``[{'goal', 'context'}]``, or
    None when the arguments are not the closed declaration's shape or ask for background work."""
    arguments = _spawned(arguments)
    if isinstance(arguments, dict) and arguments.get("background") is False:
        arguments = {name: value for name, value in arguments.items() if name != "background"}
    if not isinstance(arguments, dict) or set(arguments) != {"tasks"}:
        return None
    tasks = arguments["tasks"]
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= MAX_DELEGATED_TASKS:
        return None
    result = []
    for task in tasks:
        if (not isinstance(task, dict) or not {"goal"} <= set(task) <= {"goal", "context"}
                or not isinstance(task["goal"], str) or not task["goal"].strip()
                or not isinstance(task.get("context", ""), str)):
            return None
        result.append({"goal": task["goal"], "context": task.get("context")})
    return result


def build_delegate_frame(call_id, task, request):
    """One child round: the version 2 ``model.respond`` request of task ``task`` of the
    outstanding delegate_task call ``call_id``."""
    return {"operation": "model.delegate", "schema": 1, "call_id": call_id, "task": task, "respond": request}


def proxy_mcp_stub(name):
    """The closed declaration a guest request carries for one proxy MCP tool."""
    return {"type": "function", "function": {"name": name, "parameters": dict(PROXY_MCP_PARAMETERS)}}


def _uuid(value):
    try:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise HostProtocolError("Invalid host identifier.") from None
    return value


def _text(value, limit):
    try:
        if not isinstance(value, str) or not value or len(value.encode("utf-8")) > limit:
            raise ValueError
    except (UnicodeError, ValueError):
        raise HostProtocolError("Invalid host text.") from None
    return value


def _bounded_tree(value, depth=0, count=None, string_limit=MAX_STRING_BYTES):
    if count is None:
        count = [0]
    count[0] += 1
    if depth > MAX_DEPTH or count[0] > MAX_NODES:
        raise HostProtocolError("JSON complexity limit exceeded.")
    if isinstance(value, str):
        try:
            if len(value.encode("utf-8")) > string_limit:
                raise HostProtocolError("JSON string limit exceeded.")
        except UnicodeError:
            raise HostProtocolError("Invalid JSON string.") from None
    elif value is None or isinstance(value, (bool, int)):
        pass
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise HostProtocolError("Invalid JSON number.")
    elif not isinstance(value, (dict, list)):
        raise HostProtocolError("Invalid JSON value.")
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise HostProtocolError("Invalid JSON object key.")
            _bounded_tree(key, depth + 1, count, string_limit)
            _bounded_tree(item, depth + 1, count, string_limit)
    elif isinstance(value, list):
        for item in value:
            _bounded_tree(item, depth + 1, count, string_limit)


def canonical_json(value, *, limit=MAX_CONTEXT_BYTES):
    _bounded_tree(value)
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise HostProtocolError("Invalid JSON value.") from exc
    if not encoded or len(encoded) > limit:
        raise HostProtocolError("JSON value exceeds its byte limit.")
    return encoded


def decode_json(raw, *, limit=MAX_FRAME_BYTES, string_limit=MAX_STRING_BYTES):
    if not isinstance(raw, bytes) or not raw or len(raw) > limit:
        raise HostProtocolError("Invalid JSON frame size.")

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise HostProtocolError("Duplicate JSON object key.")
            result[key] = value
        return result

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                           parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()))
    except HostProtocolError:
        raise
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise HostProtocolError("Invalid JSON frame.") from None
    _bounded_tree(value, string_limit=string_limit)
    return value


class FrameReader:
    """Read newline-terminated frames without losing coalesced frame bytes."""

    def __init__(self, connection):
        self.connection = connection
        self.buffer = bytearray()

    def read(self, *, limit=MAX_FRAME_BYTES, string_limit=MAX_STRING_BYTES):
        while True:
            newline = self.buffer.find(b"\n")
            if newline >= 0:
                frame = bytes(self.buffer[:newline])
                del self.buffer[:newline + 1]
                return decode_json(frame, limit=limit, string_limit=string_limit)
            if len(self.buffer) > limit:
                raise HostProtocolError("Host frame exceeds its byte limit.")
            chunk = self.connection.recv(min(65536, limit + 1 - len(self.buffer)))
            if not chunk:
                raise HostProtocolError("Host frame ended without a newline.")
            self.buffer.extend(chunk)


def validate_declaration(declaration):
    """One closed function declaration; returns its name."""
    if (not isinstance(declaration, dict) or set(declaration) != {"type", "function"}
            or declaration.get("type") != "function"):
        raise HostProtocolError("Invalid tool declaration.")
    function = declaration["function"]
    if (not isinstance(function, dict) or set(function) - {"name", "description", "parameters"}
            or not {"name", "parameters"} <= set(function)
            or not isinstance(function["name"], str)
            or NAME_PATTERN.fullmatch(function["name"]) is None
            or not isinstance(function["parameters"], dict)
            or ("description" in function and not isinstance(function["description"], str))):
        raise HostProtocolError("Invalid tool declaration.")
    return function["name"]


# ADR 0096: company plugins offered with a turn, and one frame of files each.
MAX_TURN_PLUGINS = 16
MAX_PLUGIN_TOOLS = 8
MAX_PLUGIN_FILES = 64
MAX_PLUGIN_BYTES = 256 * 1024
PLUGIN_HOOKS = frozenset({"post_tool_call", "pre_tool_call", "transform_terminal_output", "transform_tool_result"})
PLUGIN_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}\Z")
BRIDGE_TOOL_NAMES = frozenset({"tool_search", "tool_describe", "tool_call"})


def plugin_files_digest(files):
    import hashlib
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


def validate_turn_plugins(plugins, host_names=frozenset()):
    """The turn's plugin entries: identity, hooks and closed tool declarations."""
    if not isinstance(plugins, list) or not plugins or len(plugins) > MAX_TURN_PLUGINS:
        raise HostProtocolError("Invalid turn plugins.")
    names, tools = set(), set()
    for entry in plugins:
        if (not isinstance(entry, dict) or set(entry) != {"name", "revision", "digest", "tools", "hooks"}
                or not isinstance(entry["name"], str) or PLUGIN_NAME.fullmatch(entry["name"]) is None
                or entry["name"] in names
                or type(entry["revision"]) is not int or not 1 <= entry["revision"] < 2**53
                or not isinstance(entry["digest"], str) or DIGEST_PATTERN.fullmatch(entry["digest"]) is None
                or not isinstance(entry["hooks"], list) or entry["hooks"] != sorted(set(entry["hooks"]))
                or not set(entry["hooks"]) <= PLUGIN_HOOKS
                or not isinstance(entry["tools"], list) or len(entry["tools"]) > MAX_PLUGIN_TOOLS
                or not entry["tools"] and not entry["hooks"]):
            raise HostProtocolError("Invalid turn plugins.")
        names.add(entry["name"])
        declared = [validate_declaration(item) for item in entry["tools"]]
        if (len(set(declared)) != len(declared) or set(declared) & tools
                or set(declared) & (RESERVED_LOCAL_TOOL_NAMES | BRIDGE_TOOL_NAMES | set(host_names))
                or any("." in name for name in declared)):
            raise HostProtocolError("Invalid turn plugins.")
        tools |= set(declared)
    canonical_json(plugins, limit=MAX_TOOL_BYTES)
    return plugins


def validate_plugin_frame(value, entry):
    """One offered plugin's files, for exactly that entry, matching its digest."""
    if (not isinstance(value, dict) or set(value) != {"operation", "schema", "name", "revision", "digest", "files"}
            or value["operation"] != "plugin" or value["schema"] != 1
            or value["name"] != entry["name"] or value["revision"] != entry["revision"]
            or value["digest"] != entry["digest"]):
        raise HostProtocolError("Invalid plugin frame.")
    files = value["files"]
    if (not isinstance(files, dict) or not 1 <= len(files) <= MAX_PLUGIN_FILES
            or any(not isinstance(path, str) or not isinstance(text, str) for path, text in files.items())
            or sum(len(text.encode("utf-8")) for text in files.values()) > MAX_PLUGIN_BYTES
            or plugin_files_digest(files) != entry["digest"]):
        raise HostProtocolError("Invalid plugin frame.")
    return value


def validate_turn(value):
    """The admitted turn; ``host_tools`` names the host tools this guest may call itself.

    ``round_limit`` is accepted and ignored: the host counts the turn's rounds (ADR 0243), so a host
    may send any value or none.
    ``run_seconds`` is the turn's run time when the host bound it longer than the default.
    """
    fields = {"operation", "schema", "text", "cache_label"}
    optional = {"host_tools", "programmatic_reads", "observation_sequence_start", "plugins", "run_seconds",
                "correction_limit", "bot_memory", "mcp_servers", "round_limit", "turn_name"} | getattr(
        _overlay, "EXTRA_TURN_FIELDS", frozenset())
    version = value.get('schema') if isinstance(value, dict) else None
    if version == 2:
        from .catalog import valid_descriptor
        fields = fields | {'catalog'}
        optional = {'observation_sequence_start', 'plugins', 'run_seconds', 'correction_limit', 'bot_memory',
                    'mcp_servers', 'driver', 'round_limit', 'turn_name'} | getattr(
            _overlay, "EXTRA_TURN_FIELDS", frozenset())
        if not valid_descriptor(value.get('catalog')):
            raise HostProtocolError('catalog-version-mismatch')
    if (not isinstance(value, dict)
            or not fields <= set(value) or set(value) - fields - optional
            or value.get("operation") != "turn" or type(version) is not int or version not in (1, 2)):
        raise HostProtocolError("Invalid host turn.")
    _text(value["text"], MAX_TURN_BYTES)
    _text(value["cache_label"], MAX_CACHE_LABEL_BYTES)
    if "run_seconds" in value and (type(value["run_seconds"]) is not int
                                   or not DEFAULT_RUN_SECONDS < value["run_seconds"] <= MAX_RUN_SECONDS):
        raise HostProtocolError("Invalid host turn run time.")
    if ("observation_sequence_start" in value
            and (type(value["observation_sequence_start"]) is not int
                 or not 1 <= value["observation_sequence_start"] <= 2**63 - 1)):
        raise HostProtocolError("Invalid host observation sequence.")
    # ADR 0068 amendment 2026-10-06: a turn allowed a second correction says so.
    if "correction_limit" in value and (type(value["correction_limit"]) is not int
                                        or value["correction_limit"] != 2):
        raise HostProtocolError("Invalid host turn correction limit.")
    # ADR 0243: the host drives this turn, and the guest only runs its tools.
    if "driver" in value and value["driver"] != "host":
        raise HostProtocolError("Invalid host turn driver.")
    # ADR 0052 amendment 2026-10-08: only the folder name of this bot's note.
    if "bot_memory" in value:
        _uuid(value["bot_memory"])
    # ADR 0300 decision 6: the name this turn's requests to the route proxy carry. Not authority.
    if "turn_name" in value:
        _uuid(value["turn_name"])
    # ADR 0230: the registered MCP servers this guest's own MCP client
    # reaches through the host route proxy, by label.
    if "mcp_servers" in value:
        labels = value["mcp_servers"]
        if (not isinstance(labels, list) or not 1 <= len(labels) <= MAX_PROXY_MCP_SERVERS
                or labels != sorted(set(labels))
                or any(not isinstance(label, str) or MCP_LABEL.fullmatch(label) is None for label in labels)):
            raise HostProtocolError("Invalid host turn MCP servers.")
    if "host_tools" in value:
        tools = value["host_tools"]
        if not isinstance(tools, list) or not tools or len(tools) > MAX_HOST_TOOLS:
            raise HostProtocolError("Invalid host tool declarations.")
        canonical_json(tools, limit=MAX_TOOL_BYTES)
        names = [validate_declaration(declaration) for declaration in tools]
        if len(set(names)) != len(names) or set(names) & RESERVED_LOCAL_TOOL_NAMES:
            raise HostProtocolError("Invalid host tool declarations.")
    if "programmatic_reads" in value:
        reads = value["programmatic_reads"]
        if (not isinstance(reads, list) or not reads or len(reads) > MAX_HOST_TOOLS
                or reads != sorted(set(reads))
                or any(not isinstance(name, str) or NAME_PATTERN.fullmatch(name) is None
                       for name in reads)):
            raise HostProtocolError("Invalid programmatic read tools.")
        host_names = {item["function"]["name"] for item in value.get("host_tools", [])}
        if not set(reads) <= host_names:
            raise HostProtocolError("Programmatic read tool is not a host tool.")
    if "plugins" in value:
        validate_turn_plugins(value["plugins"], {item["function"]["name"] for item in value.get("host_tools", [])})
    if _overlay is not None:
        _overlay.validate_turn_extras(value, HostProtocolError)
    return value


def build_tool_call(request_id, round_number, call, *, result_files=False):
    """The guest's request to run one host-observed call of the current round.
    ``result_files`` says the guest can save a whole result (ADR 0129)."""
    value = {"operation": "tool.call", "schema": 1, "request": request_id, "round": round_number,
             "call_id": call["id"], "name": call["name"], "arguments": call["arguments"]}
    if result_files:
        value["result_files"] = 1
    return value


def build_programmatic_read(request_id, round_number, parent_call_id, call_id, name, arguments):
    return {"operation": "tool.read", "schema": 1, "request": request_id,
            "round": round_number, "parent_call_id": parent_call_id,
            "call_id": call_id, "name": name, "arguments": arguments}


def validate_programmatic_read_result(value, request):
    fields = {"operation", "schema", "request", "round", "parent_call_id",
              "call_id", "name", "content"}
    if (not isinstance(value, dict) or set(value) != fields
            or value.get("operation") != "tool.read.result" or value.get("schema") != 1
            or any(value.get(key) != request[key] for key in (
                "request", "round", "parent_call_id", "call_id", "name"))):
        raise HostProtocolError("Invalid programmatic read result.")
    _uuid(value["request"])
    _uuid(value["parent_call_id"])
    _uuid(value["call_id"])
    _text(value["content"], MAX_RECORD_BYTES)
    return value


def validate_event(value, request_id, round_number, *, declared_tools=(), answer_bytes=0,
                   observed_call_ids=(), observed_calls=None, host_result_ids=()):
    """Validate one host event against this round's observations so far.

    ``observed_calls`` pairs (id, name) of tool calls already seen this round and
    supersedes ``observed_call_ids`` when given. A tool call whose name is not in
    the guest-declared tools is accepted provisionally; the bridge denies the
    round at its terminal unless the host delivered a result for that call.
    """
    base = {"operation", "schema", "request", "round", "type"}
    if (not isinstance(value, dict) or not base <= set(value)
            or value.get("operation") != "model.event" or value.get("schema") != 2
            or value.get("request") != request_id or value.get("round") != round_number):
        raise HostProtocolError("Invalid host model event.")
    _uuid(value["request"])
    if observed_calls is not None:
        observed_call_ids = tuple(call_id for call_id, _name in observed_calls)
    if value["type"] == "text":
        if set(value) != base | {"text"}:
            raise HostProtocolError("Invalid host text event.")
        _text(value["text"], MAX_ANSWER_BYTES)
        size = len(value["text"].encode("utf-8"))
        if type(answer_bytes) is not int or answer_bytes < 0 or answer_bytes + size > MAX_ANSWER_BYTES:
            raise HostProtocolError("Host answer exceeds its byte limit.")
    elif value["type"] == "tool_call":
        if set(value) != base | {"call"}:
            raise HostProtocolError("Invalid host tool-call event.")
        call = value["call"]
        if not isinstance(call, dict) or set(call) != {"id", "name", "arguments"}:
            raise HostProtocolError("Invalid host tool call.")
        call_id = _uuid(call["id"])
        name = call.get("name")
        if (not isinstance(name, str) or NAME_PATTERN.fullmatch(name) is None
                or not isinstance(call.get("arguments"), dict)):
            raise HostProtocolError("Undeclared or invalid host tool call.")
        canonical_json(call["arguments"], limit=MAX_ARGUMENT_BYTES)
        if (call_id in observed_call_ids or len(observed_call_ids) >= MAX_TOOL_CALLS
                or len(set(observed_call_ids)) != len(observed_call_ids)):
            raise HostProtocolError("Repeated or excessive host tool call.")
    elif value["type"] == "tool_result":
        if set(value) != base | {"result"}:
            raise HostProtocolError("Invalid host tool-result event.")
        result = value["result"]
        if not isinstance(result, dict) or set(result) != {"tool_call_id", "name", "content"}:
            raise HostProtocolError("Invalid host tool result.")
        call_id = _uuid(result["tool_call_id"])
        expected = dict(observed_calls or ()).get(call_id)
        if expected is None or result["name"] != expected:
            raise HostProtocolError("Host tool result has no matching observed call.")
        if call_id in host_result_ids:
            raise HostProtocolError("Repeated host tool result.")
        _text(result["content"], MAX_RECORD_BYTES)
    elif value["type"] == "terminal":
        if set(value) not in (base | {"outcome"}, base | {"outcome", "usage"}):
            raise HostProtocolError("Invalid host terminal event.")
        if value["outcome"] not in {
            "completed", "tool_results_required", "continuation_required", "denied", "failed", "canceled",
            "unknown", "round_limit",
        }:
            raise HostProtocolError("Unsupported text-only host outcome.")
        if "usage" in value:
            usage = value["usage"]
            if (not isinstance(usage, dict) or set(usage) != {"input_tokens", "output_tokens"}
                    or any(type(item) is not int or not 0 <= item <= 2**63 - 1
                           for item in usage.values())):
                raise HostProtocolError("Invalid host token usage.")
    else:
        raise HostProtocolError("Unsupported host event.")
    return value


def single_tool_search_call(value):
    """Return the one closed semantic call in either supported bridge wrapper.

    A batch never becomes several effects under one observed call identifier.
    Callers retain the original wrapper for exact provider and guest matching.
    """
    if not isinstance(value, dict):
        return None
    if set(value) == {'calls'}:
        calls = value['calls']
        if not isinstance(calls, list) or len(calls) != 1:
            return None
        value = calls[0]
    if (not isinstance(value, dict) or set(value) != {'name', 'arguments'}
            or not isinstance(value['name'], str)
            or not isinstance(value['arguments'], dict)):
        return None
    return value


if _overlay is not None:
    _overlay.bind_protocol(sys.modules[__name__])
