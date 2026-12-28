"""Run the guest tools for a host-driven turn (ADR 0243 section 2).

The host drives the turn. This module runs one tool call at a time for it and has no
model client and no prompt. Hermes stays a library of tools here: the calls go
through its dispatcher, with no AIAgent. The evidence is
docs/hermes-tool-runner-spike-results.md.

ADR 0300: one runner serves several turns at once, each on the thread of its own connection.
A turn's state is in its ``TurnScope``; Hermes keys terminals, kernels and processes by task,
so each turn has its own tasks.

These are application guards. The operating-system boundary is the per-user microVM.
"""
from contextlib import nullcontext
import contextvars
import importlib
import json
import logging
import os
from pathlib import Path
import queue
import re
import shlex
import stat
import sys
import threading
from uuid import UUID

try:
    _overlay = (importlib.import_module('.hermes_overlay', __package__) if __package__
                else importlib.import_module('hermes_overlay'))
except ModuleNotFoundError as exc:
    if exc.name != (f'{__package__}.hermes_overlay' if __package__ else 'hermes_overlay'):
        raise
    _overlay = None

from . import turn_scope
from .bridge import _bounded_result, over_record_bound
from .catalog import BRIDGE_BY_NAME
from .file_lock import FileLockError, FileLockTimeout, extract_mutation_paths, file_mutation_lock
from .hashline_edit import (
    _CONFUSABLE_MAP,
    _normalize_confusables_with_map,
    augment_hashline_tool_definitions,
    format_hashlines,
    install_hashline_patch_wrapper,
)
from .protocol import HostProtocolError, canonical_json
from .tool_frames import (
    CONTEXT_EXPORT, MAX_CONTEXT_BYTES, build_context_exported,
    MAX_EXPORTED_BYTES, MAX_EXPORTED_NOTES, MAX_NOTE_BYTES, NOTES_EXPORT, TURN_CLOSE, FrameDenied, build_notes_exported,
    build_tool_catalog, build_tool_result, validate_tool_cancel, validate_tool_run, validate_turn_close,
)

# A file frame is larger than an ordinary frame; the host binds what it sends.
MAX_DEMULTIPLEXED_BYTES = 6_000_000
CHECKPOINTED_TOOLS = ('write_file', 'patch')
# Host tools that the host relays through this runner and that the bridge serves itself, with no Hermes entry.
RELAYED_HOST_TOOLS = ('room.skill.run',)
# Hermes refuses these in its dispatcher, because they use a store of the agent.
STORE_TOOLS = ('todo_list', 'memory')
CHECKPOINT_LIMITS = dict(max_snapshots=10, max_total_size_mb=128, max_file_size_mb=8)
PATH_SANITIZED_TOOLS = frozenset({'read_file', 'write_file', 'patch', 'search_files'})
_LITERAL_TRAILING_WS_RE = re.compile(r'(?:\\[nrt])+$')
_PROC_CMD_RE = re.compile(r'(?:^|[;&|(\n])\s*(?:(?:sudo|env)\s+)*(pkill|pgrep)\b([^;&|\n)]*)')
_PKILL_VALUE_FLAGS = frozenset({
    '-u', '-U', '-G', '-g', '-P', '-s', '-t', '-F', '-O', '-d',
    '--uid', '--euid', '--gid', '--parent', '--session', '--terminal', '--pidfile',
    '--signal', '--ns', '--nslist', '--older', '--delimiter', '--cgroup',
})
_PATCH_MISMATCH_MARKERS = (
    'old_string not found', 'string not found', 'text not found',
    'could not find', 'did not match', 'no match', 'mismatch',
)
_PATCH_HINT_MAX_BYTES = 200


def _sanitize_path_arg(value):
    """Strip surrounding whitespace/quotes and stray trailing literal \\n/\\r/\\t; restore dropped leading /."""
    if not isinstance(value, str):
        return value
    cleaned = value.strip()
    while True:
        prev = cleaned
        if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
            cleaned = cleaned[1:-1].strip()
        cleaned = _LITERAL_TRAILING_WS_RE.sub('', cleaned).strip()
        if cleaned == prev:
            break
    if cleaned.startswith('run/workspace/home/'):
        cleaned = '/' + cleaned
    return cleaned


def _self_matching_pkill_error(command):
    """Return a self-correcting error message if a terminal command has a self-matching pkill/pgrep -f."""
    if not isinstance(command, str) or ('pkill' not in command and 'pgrep' not in command):
        return None
    for match in _PROC_CMD_RE.finditer(command):
        tool = match.group(1)
        args_str = match.group(2)
        args_start = match.start(2)
        try:
            tokens = shlex.split(args_str)
        except ValueError:
            continue
        has_full = False
        after_dd = False
        skip_next = False
        pattern = None
        for token in tokens:
            if skip_next:
                skip_next = False
                continue
            if after_dd:
                pattern = token
                break
            if token == '--':
                after_dd = True
                continue
            if token == '--full':
                has_full = True
                continue
            if token in _PKILL_VALUE_FLAGS:
                skip_next = True
                continue
            if token.startswith('--'):
                continue
            if token.startswith('-') and len(token) > 1:
                if 'f' in token[1:]:
                    has_full = True
                continue
            pattern = token
            break
        if not has_full or pattern is None or len(pattern) < 3 or '$' in pattern or '`' in pattern:
            continue
        # Remove the single pattern occurrence inside args_str and check if it appears elsewhere in command.
        rel_idx = args_str.find(pattern)
        if rel_idx == -1:
            continue
        pat_start = args_start + rel_idx
        pat_end = pat_start + len(pattern)
        elsewhere = command[:pat_start] + command[pat_end:]
        if pattern in elsewhere:
            return (
                f'Blocked self-matching `{tool} -f` command: the literal pattern {pattern!r} '
                f'appears elsewhere in this command string, so `{tool} -f` can match its own shell '
                'wrapper via /proc/PID/cmdline (killing the terminal command itself). '
                'Use `pkill -x <name>` (exact process name), track the process with a PID file '
                '(`kill "$(cat app.pid)"`), or bracket the first character (`[p]attern`) instead.'
            )
    return None


def _truncate_utf8(text, max_bytes):
    raw = text.encode('utf-8')
    if len(raw) <= max_bytes:
        return text
    return raw[:max(0, max_bytes - 3)].decode('utf-8', 'ignore') + '...'


def _enrich_patch_error(result, arguments, *, base_dir=None):
    """Append nearest-match line hint, confusable detection, and stale-file nudge to patch mismatch errors."""
    if not isinstance(result, str) or not isinstance(arguments, dict):
        return result
    old_string = arguments.get('old_string')
    path_arg = arguments.get('path')
    if not isinstance(old_string, str) or not old_string or not isinstance(path_arg, str) or not path_arg:
        return result
    try:
        parsed = json.loads(result)
    except ValueError:
        return result
    if not isinstance(parsed, dict) or parsed.get('success') is not False:
        return result
    error_text = parsed.get('error')
    if not isinstance(error_text, str):
        return result
    lowered = error_text.lower()
    if ('file not found' in lowered or 'no such file' in lowered
            or not any(marker in lowered for marker in _PATCH_MISMATCH_MARKERS)):
        return result
    first_line = next((line for line in old_string.splitlines() if line.strip()), '')
    hints = []
    max_bytes = CHECKPOINT_LIMITS['max_file_size_mb'] * 1024 * 1024
    try:
        raw_path = Path(path_arg)
        if raw_path.is_absolute():
            target = raw_path
        else:
            root = Path(base_dir or '/run/workspace/home').resolve()
            candidate = (root / raw_path).resolve()
            if not candidate.is_relative_to(root):
                return result
            target = candidate
        info = os.stat(target)
        if not stat.S_ISREG(info.st_mode):
            return result
    except (OSError, ValueError):
        return result
    try:
        if info.st_size <= max_bytes:
            content = target.read_text(encoding='utf-8', errors='replace')
            file_lines = content.splitlines()
            if first_line:
                id_tokens = re.findall(r'[A-Za-z0-9_./:-]+', first_line)
                tokens = id_tokens if id_tokens else first_line.split()
                longest = max(tokens, key=len) if tokens else first_line.strip()
                norm_longest, _ = _normalize_confusables_with_map(longest)
                best_exact = None
                best_norm = None
                for lineno, line in enumerate(file_lines, start=1):
                    if best_exact is None and longest in line:
                        best_exact = (lineno, line)
                        break
                    if best_norm is None:
                        norm_line, _ = _normalize_confusables_with_map(line)
                        if norm_longest and norm_longest in norm_line:
                            best_norm = (lineno, line)
                match = best_exact or best_norm
                if match is not None:
                    lineno, line = match
                    hints.append(f'Nearest match: line {lineno}: {_truncate_utf8(line, _PATCH_HINT_MAX_BYTES)}')
                    has_confusable = any(ch in _CONFUSABLE_MAP for ch in old_string) or any(
                        ch in _CONFUSABLE_MAP for ch in line
                    )
                    if has_confusable:
                        hints.append(
                            'Typography confusables detected (e.g. smart quotes, em/en dash, or NBSP) '
                            'between old_string and the file.'
                        )
                elif any(ch in _CONFUSABLE_MAP for ch in old_string) or any(
                    ch in _CONFUSABLE_MAP for ch in content
                ):
                    hints.append(
                        'Typography confusables detected (e.g. smart quotes, em/en dash, or NBSP) '
                        'between old_string and the file.'
                    )
    except (OSError, UnicodeError, ValueError):
        pass
    hints.append('The file may have changed since you last read it.')
    parsed['error'] = error_text.rstrip() + '\n' + '\n'.join(hints)
    return canonical_json(parsed).decode()


class HermesTools:
    """The Hermes side of the runner, with no AIAgent.
    All its private names are in seams.py (ADR 0243 section 10)."""

    def __init__(self, base_url, bridge, *, mcp_config=None, local_tools=None):
        from . import bootstrap
        from .bridge import _split_tools
        self.split_tools = _split_tools
        turn = bridge.turn
        if local_tools is None:
            local_tools = not Path('/run/workspace/hermes/text-only').exists()
        self.local_tools = local_tools
        labels = tuple(turn.get('mcp_servers') or ()) if local_tools else ()
        fetch_env = _overlay.turn_env_fetcher(bridge, turn) if _overlay is not None else None
        self.mcp_manager = (bootstrap.LocalMCPManager.from_path(mcp_config or bootstrap.MCP_CONFIG_PATH,
                                                                reserved=labels, fetch_env=fetch_env)
                            if local_tools else None)
        self.proxy_labels = labels
        bot_memory = turn.get('bot_memory')
        self.own_note = bot_memory is not None
        bootstrap.install_upstream_seams(base_url)
        self.config = bootstrap.turn_config(base_url, bot_memory=bot_memory)
        # ADR 0300: the seams read this turn from the thread of its connection and the threads it starts.
        self.scope = turn_scope.TurnScope(bridge=bridge, config=self.config, bot_memory=bot_memory,
                                          mcp_manager=self.mcp_manager, name=turn.get('turn_name'))
        self.entered = turn_scope.enter(self.scope)
        self.labels_held = labels
        try:
            with turn_scope.SURFACE:
                self._build_surface(bootstrap, bridge, labels, local_tools)
        except BaseException:
            try:
                bootstrap.close_proxy_mcp(self.labels_held, self.scope.key)
                with turn_scope.SURFACE:
                    bootstrap.drop_turn_tools(self.scope.key)
                    company = getattr(self, 'company', None)
                    if company is not None:
                        bootstrap.unpin_plugin_tools(getattr(self, 'pinned_plugin_tools', ()))
                        company.close()
            finally:
                turn_scope.leave(self.entered)
            raise

    def _build_surface(self, bootstrap, bridge, labels, local_tools):
        """Change the shared Hermes registry and read this turn's surface, one turn at a time."""
        from .company_plugins import CompanyPlugins
        from .file_undo import bind_checkpoint_manager
        bootstrap.set_lazy_install_gate(self.config, False)
        self.company = CompanyPlugins(bridge.plugin_files if local_tools else ()).load()
        self.pinned_plugin_tools = bootstrap.pin_plugin_tools(self.company.tool_names)
        proxy_names = bootstrap.register_proxy_mcp(labels, self.scope.name) if labels else frozenset()
        bootstrap.register_host_tools(bridge.host_tools, self.scope.key)
        toolsets = [*(bootstrap.LOCAL_TOOLSETS if local_tools else ()), bootstrap.HOST_TOOLSET]
        if self.mcp_manager is not None and self.mcp_manager.enabled:
            bootstrap.register_mcp_tools()
            toolsets.append(bootstrap.MCP_TOOLSET)
        toolsets += [f'mcp-{label}' for label in labels]
        toolsets += [name for name in self.company.toolsets if name not in toolsets]
        disabled = list(bootstrap.PROHIBITED_TOOLSETS)
        import model_tools
        from tools.budget_config import DEFAULT_BUDGET
        from tools.checkpoint_manager import CheckpointManager
        from tools.memory_tool_store import MemoryStore
        from tools.registry import registry
        from tools.todo_tool import TodoStore
        self.model_tools, self.registry, self.budget = model_tools, registry, DEFAULT_BUDGET
        # Wrap Hermes's registered `patch` handler so ADR 0300 pre_tool_call hooks
        # and write-safety checks always run before any hashline file read or write.
        install_hashline_patch_wrapper(registry, max_file_bytes=CHECKPOINT_LIMITS['max_file_size_mb'] * 1024 * 1024)
        definitions = model_tools.get_tool_definitions(enabled_toolsets=toolsets, disabled_toolsets=disabled,
                                                       quiet_mode=True)
        bridge.plugins_loaded(self.company)
        bridge.proxy_mcp_loaded(proxy_names)
        bootstrap.set_lazy_install_gate(self.config, True)
        self.definitions = augment_hashline_tool_definitions(
            self.split_tools(definitions, bridge.host_tools, bridge.plugin_tools, proxy_names)
        )
        self.enabled = sorted(item['function']['name'] for item in definitions)
        self.memory = MemoryStore()
        self.memory.load_from_disk()
        self.stores = {'todo_list': TodoStore(), 'memory': self.memory}
        self.checkpoints = bind_checkpoint_manager(CheckpointManager(enabled=True, **CHECKPOINT_LIMITS))
        self.scope.checkpoints = self.checkpoints
        self.agent_view = type('AgentView', (), {'_checkpoint_mgr': self.checkpoints})()

    def declarations(self):
        return list(self.definitions)

    def call(self, name, arguments, *, task_id, call_id):
        from agent.tool_executor import _ensure_file_checkpoint
        from agent.turn_explainers import _extract_landed_file_mutation_paths, file_mutation_result_landed
        from tools.terminal_tool_lifecycle import get_active_env
        from tools.tool_result_storage import maybe_persist_tool_result
        # ADR 0300: models can repeat call IDs across turns, and Hermes keys its hook gate and its
        # result spill by this ID, so concurrent turns would skip a hook or share a spill file.
        record_id, call_id = call_id, self.scope.task(call_id)
        dispatch_args = arguments
        if isinstance(dispatch_args, dict):
            if name in PATH_SANITIZED_TOOLS and 'path' in dispatch_args:
                sanitized = _sanitize_path_arg(dispatch_args['path'])
                if sanitized != dispatch_args['path']:
                    dispatch_args = {**dispatch_args, 'path': sanitized}
            if name == 'read_file' and 'hashlines' in dispatch_args:
                dispatch_args = {k: v for k, v in dispatch_args.items() if k != 'hashlines'}
            if name == 'terminal':
                pkill_error = _self_matching_pkill_error(dispatch_args.get('command'))
                if pkill_error is not None:
                    return canonical_json({'success': False, 'error': pkill_error}).decode()

        def _dispatch_call():
            if name in CHECKPOINTED_TOOLS:
                _ensure_file_checkpoint(self.agent_view, name, dispatch_args, task_id)
            if name == 'memory' and dispatch_args.get('target') == 'memory' and not self.own_note:
                # Hermes's agent gives this store no memory target when `memory_enabled` is false.
                dispatched = canonical_json({'success': False, 'error': 'This agent has no own note in this turn.'}).decode()
            elif name in STORE_TOOLS:
                dispatched = self.registry.dispatch(name, dispatch_args, store=self.stores[name])
            else:
                dispatched = self.model_tools.handle_function_call(
                    name, dispatch_args, task_id=task_id, tool_call_id=call_id,
                    session_id=self.scope.key, enabled_tools=self.enabled)
            if name in CHECKPOINTED_TOOLS and file_mutation_result_landed(name, dispatched):
                for path in _extract_landed_file_mutation_paths(name, dispatch_args, dispatched):
                    self.checkpoints.record_agent_write(path)
            return dispatched

        if name in CHECKPOINTED_TOOLS:
            try:
                with file_mutation_lock(extract_mutation_paths(name, dispatch_args)):
                    result = _dispatch_call()
            except FileLockTimeout:
                result = canonical_json({
                    'success': False,
                    'error': 'File is currently locked by another running task; retry shortly.',
                }).decode()
            except FileLockError as exc:
                logging.getLogger(__name__).warning('Advisory file lock unavailable: %s', exc)
                result = _dispatch_call()
        else:
            result = _dispatch_call()
        if name == 'patch' and isinstance(result, str):
            env = get_active_env(task_id)
            base_dir = getattr(env, 'cwd', None) or '/run/workspace/home'
            result = _enrich_patch_error(result, dispatch_args, base_dir=base_dir)
        if name == 'read_file' and isinstance(arguments, dict) and arguments.get('hashlines') is True and isinstance(result, str):
            offset = arguments.get('offset', 1)
            start_line = offset if (type(offset) is int and offset >= 1) else 1
            try:
                import json as _json
                parsed = _json.loads(result)
                if (isinstance(parsed, dict) and parsed.get('success') is not False
                        and isinstance(parsed.get('content'), str)):
                    parsed['content'] = format_hashlines(
                        parsed['content'], start_line=start_line, strip_prefixes=True,
                    )
                    result = canonical_json(parsed).decode()
            except ValueError:
                pass
        # ADR 0129 amendment (2026-12-19): a result that the turn record cannot hold whole goes to a file, as
        # Hermes saves a result over its own threshold: the model gets a preview and the path, and reads the
        # part that it needs. Before, a result between the record bound and that threshold was cut and lost.
        # read_file keeps its pinned threshold, so a saved result never makes a new saved result.
        # A saved file holds no RPC token of this runner's kernels, whichever threshold saves it.
        threshold = None
        if isinstance(result, str):
            from .bootstrap import without_rpc_tokens
            result = without_rpc_tokens(result)
            if (self.budget.resolve_threshold(name) != float('inf') and over_record_bound(
                    {'role': 'tool', 'tool_call_id': record_id, 'name': name, 'content': result})):
                threshold = 0
        return maybe_persist_tool_result(content=result, tool_name=name, tool_use_id=call_id,
                                         env=get_active_env(task_id), config=self.budget, threshold=threshold)

    def stop(self, thread_id):
        from tools.interrupt import set_interrupt
        set_interrupt(True, thread_id)

    def release(self, thread_id):
        from tools.interrupt import set_interrupt
        set_interrupt(False, thread_id)

    def close(self, task_ids):
        """Stop this turn's processes and kernels only: other turns of the runner go on (ADR 0300)."""
        from tools.code_kernel import shutdown_kernels_for_owner
        from tools.process_registry import process_registry
        from tools.terminal_tool_lifecycle import cleanup_vm
        tasks = set(task_ids)
        for process in process_registry.list_sessions():
            if (process.get('status') == 'running' and not process.get('persist_on_release')
                    and (process.get('owner_task_id') or process.get('task_id')) in tasks):
                process_registry.kill_process(process['session_id'])
        for task_id in sorted(tasks):
            shutdown_kernels_for_owner(task_id)
            cleanup_vm(task_id)
        from . import bootstrap
        try:
            if self.mcp_manager is not None:
                self.mcp_manager.close()
            bootstrap.close_proxy_mcp(self.labels_held, self.scope.key)
        finally:
            try:
                with turn_scope.SURFACE:
                    bootstrap.drop_turn_tools(self.scope.key)
                    bootstrap.unpin_plugin_tools(self.pinned_plugin_tools)
                    self.company.close()
            finally:
                turn_scope.leave(self.entered)


def exported_notes(home=None):
    """ADR 0243 section 5: all the member's note files as text, or None when they do not all
    fit or one cannot be read, because a partial copy would hide the rest for good. It only
    reads them: a file stays on the computer."""
    root = Path(home or os.environ.get('HERMES_HOME', '/run/workspace/hermes')) / 'memories'
    found = [('shared', '', root / 'MEMORY.md'), ('profile', '', root / 'USER.md')]
    bots = root / 'bots'
    if bots.is_dir() and not bots.is_symlink():
        for folder in sorted(bots.iterdir()):
            try:
                bot = str(UUID(folder.name))
            except ValueError:
                continue
            if bot == folder.name:
                found.append(('bot', bot, folder / 'MEMORY.md'))
    notes, size = [], 0
    for scope, bot, path in found:
        if not path.exists() and not path.is_symlink():
            continue
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_NOTE_BYTES:
                return None
            notes.append({'scope': scope, 'bot': bot, 'text': path.read_text(encoding='utf-8')})
        except (OSError, UnicodeError):
            return None
        size += path.stat().st_size + 128
        if len(notes) > MAX_EXPORTED_NOTES or size > MAX_EXPORTED_BYTES:
            return None
    return notes


def exported_context():
    """ADR 0243 section 6: the two reads as the model would get them, or '' for one that failed
    or does not fit. They run at the end of a turn, when no tool can still change a file."""
    from .project_context import bounded_project_context
    from .skills import bounded_skills_list

    def read(reader):
        try:
            text = reader({})
        except (OSError, UnicodeError, ValueError):
            return ''
        fits = text.startswith('{"success":true') and len(text.encode('utf-8')) <= MAX_CONTEXT_BYTES
        return text if fits else ''
    return read(bounded_project_context), read(bounded_skills_list)


class FrameDemultiplexer:
    """One reader for the channel. Cancel and close act at once, and each other frame
    goes to the call that waits for it, through the same ``read`` as ``FrameReader``."""

    def __init__(self, reader, on_cancel, on_lost):
        self.reader, self.on_cancel, self.on_lost = reader, on_cancel, on_lost
        self.runs, self.answers = queue.Queue(), queue.Queue()
        self.thread = threading.Thread(target=self._pump, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def _pump(self):
        try:
            while True:
                frame = self.reader.read(limit=MAX_DEMULTIPLEXED_BYTES, string_limit=MAX_DEMULTIPLEXED_BYTES)
                operation = frame.get('operation') if isinstance(frame, dict) else None
                if operation in ('tool.run', NOTES_EXPORT['operation'], CONTEXT_EXPORT['operation']):
                    self.runs.put(frame)
                elif operation == 'tool.cancel':
                    self.on_cancel(validate_tool_cancel(frame)['call_id'])
                elif operation == TURN_CLOSE['operation']:
                    self.runs.put(validate_turn_close(frame))
                    return
                else:
                    self.answers.put(frame)
        except (HostProtocolError, FrameDenied, OSError, ValueError) as error:
            failure = error if isinstance(error, HostProtocolError) else HostProtocolError('Host channel failed.')
            # No host waits for the running call now, so it must not run on.
            self.on_lost()
            self.runs.put(failure)
            self.answers.put(failure)

    def read(self, **_limits):
        frame = self.answers.get()
        if isinstance(frame, BaseException):
            raise frame
        return frame

    def next_run(self):
        frame = self.runs.get()
        if isinstance(frame, BaseException):
            raise frame
        return frame


class ToolRunner:
    """Serve one host-driven turn: the catalog, then one ``tool.run`` at a time."""

    def __init__(self, bridge, tools):
        self.bridge, self.tools = bridge, tools
        self.connection = bridge.connection
        self.last_round = 1
        self.seen, self.tasks = set(), set()
        self.running = None  # (call ID, thread ID) of the call that runs now
        self.lock = threading.Lock()
        self.send_lock = threading.Lock()

    def task(self, task_id):
        scope = getattr(self.tools, 'scope', None)
        return scope.task(task_id) if scope is not None else task_id

    def send(self, frame):
        with self.send_lock:
            self.connection.sendall(canonical_json(frame, limit=2 * 1024 * 1024) + b'\n')

    def cancel(self, call_id):
        with self.lock:
            # A cancel for a call that has ended is not an error: the frames crossed.
            if self.running is not None and self.running[0] == call_id:
                self.tools.stop(self.running[1])

    def stop_running(self):
        with self.lock:
            if self.running is not None:
                self.tools.stop(self.running[1])

    def run_one(self, frame):
        call_id, name = frame['call_id'], frame['name']
        if call_id in self.seen:
            raise HostProtocolError('Host repeated a tool call.')
        self.seen.add(call_id)
        task_id = self.task(frame['task_id'])
        self.tasks.add(task_id)
        self.last_round = frame['round']
        # The bridge's host calls name this one call, as they name a pending call of the Hermes loop.
        self.bridge.hold_call({'id': call_id, 'name': name, 'arguments': frame['arguments']}, frame['round'])
        outcome = {}

        def work():
            with self.lock:
                self.running = (call_id, threading.get_ident())
            try:
                call_env = _overlay.prepare_call_env(self) if _overlay is not None else None
                with (_overlay.call_env_scope(call_env) if (_overlay is not None and call_env) else nullcontext()):
                    # ADR 0292: a room computer is text-only, so no host tool is registered in Hermes there;
                    # the host relays room.skill.run here only so the bridge can stream its files.
                    if name in BRIDGE_BY_NAME or name in RELAYED_HOST_TOOLS:
                        # Hermes unwraps tool_call in its dispatcher, so these go straight to the host,
                        # as the Hermes loop sends them. A copy tool streams its file here.
                        outcome['content'] = self.bridge.call_tool(name, frame['arguments'])
                    else:
                        outcome['content'] = self.tools.call(name, frame['arguments'], task_id=task_id,
                                                             call_id=call_id)
            except Exception as error:  # A tool failure is a result for the model, as in the Hermes loop.
                outcome['content'] = canonical_json({'error': f'{type(error).__name__}: {error}'}).decode()
            finally:
                with self.lock:
                    self.running = None
                self.tools.release(threading.get_ident())

        # The call's thread sees this turn's scope, as Hermes's own tool threads do.
        thread = threading.Thread(target=contextvars.copy_context().run, args=(work,), daemon=True)
        thread.start()
        thread.join()
        # A result that the turn's history stores holds no RPC token of this runner's kernels.
        from .bootstrap import without_rpc_tokens
        content = _bounded_result({'role': 'tool', 'tool_call_id': call_id, 'name': name,
                                   'content': without_rpc_tokens(outcome['content'])})
        try:
            self.send(build_tool_result(call_id, content))
        except OSError as error:
            raise HostProtocolError('Host channel failed.') from error

    def serve(self):
        if _overlay is not None:
            _overlay.before_serve(self)
        self.bridge.sensor.round(1)
        self.send(build_tool_catalog(self.tools.declarations()))
        frames = FrameDemultiplexer(self.bridge.reader, self.cancel, self.stop_running).start()
        self.bridge.reader = frames
        try:
            while True:
                frame = frames.next_run()
                if frame == TURN_CLOSE:
                    self.bridge.sensor.stop(self.last_round)
                    return
                if frame == NOTES_EXPORT:
                    notes = exported_notes()
                    self.send(build_notes_exported([] if notes is None else notes, complete=notes is not None))
                    continue
                if frame == CONTEXT_EXPORT:
                    self.send(build_context_exported(*exported_context()))
                    continue
                try:
                    validate_tool_run(frame)
                except FrameDenied as error:
                    raise HostProtocolError(str(error)) from error
                self.run_one(frame)
        finally:
            self.tools.close(sorted(self.tasks))


if _overlay is not None:
    _overlay.bind_tool_runner(sys.modules[__name__], ToolRunner)
