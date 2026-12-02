"""Bounded, user-visible adapter for Hermes workspace file checkpoints."""

import copy
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess


WORKSPACE_ROOT = Path("/run/workspace/home")
MAX_SNAPSHOTS = 10
MAX_TOTAL_SIZE_MB = 128
MAX_FILE_SIZE_MB = 8
MAX_DIFF_BYTES = 8 * 1024
MAX_RESULT_BYTES = 14 * 1024
MAX_PATH_BYTES = 1024
MAX_REPORTED_PATHS = 64
FILE_UNDO_TOOLSET = "file_undo"
GAP_DIRECTORY = "undo-gaps"

logger = logging.getLogger(__name__)


def _sync_workspace(path):
    """Flush the persistent guest filesystem before a guest may be fenced."""
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        syncfs = ctypes.CDLL(None, use_errno=True).syncfs
        syncfs.argtypes = (ctypes.c_int,)
        syncfs.restype = ctypes.c_int
        if syncfs(descriptor) != 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
    finally:
        os.close(descriptor)


def _project_key(workdir):
    return hashlib.sha256(str(workdir).encode("utf-8")).hexdigest()[:16]


def _unreadable_project_ref(workdir):
    """Distinguish a broken existing Git ref from a project with no checkpoints."""
    from tools.checkpoint_manager import CHECKPOINT_BASE

    project = _project_key(workdir)
    store = Path(CHECKPOINT_BASE) / "store"
    if not (store / "HEAD").is_file():
        return False
    environment = os.environ.copy()
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_NAMESPACE",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
        environment.pop(key, None)
    try:
        result = subprocess.run(
            ("git", f"--git-dir={store}", "show-ref", "--verify", "--quiet",
             f"refs/hermes/{project}"),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, env=environment, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return True
    return result.returncode != 1


def _gap_path(workdir):
    """A marker that the last change in `workdir` has no checkpoint. Its time
    is when that began. It lives beside Hermes's store, not in it."""
    try:
        from tools.checkpoint_manager import _resolve_checkpoint_base
        base = _resolve_checkpoint_base()
    except ImportError:  # Hermes 0.21.5 has one fixed base (seams.FALLBACKS).
        from tools.checkpoint_manager import CHECKPOINT_BASE as base
    return Path(base) / GAP_DIRECTORY / _project_key(workdir)


def _note_gap(workdir):
    path = _gap_path(workdir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=False)
    except FileExistsError:
        pass
    except OSError:
        logger.warning("A missing file checkpoint could not be recorded.")


def _clear_gap(workdir):
    try:
        _gap_path(workdir).unlink(missing_ok=True)
    except OSError:
        logger.warning("A file checkpoint gap could not be cleared.")


def _gap_since(workdir):
    try:
        changed = _gap_path(workdir).stat().st_mtime
    except OSError:
        return None
    return datetime.fromtimestamp(changed, timezone.utc).isoformat(timespec="seconds")


def _failure(message):
    return {"success": False, "error": message,
            "external_effects_undone": False}


def _json(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(encoded) > MAX_RESULT_BYTES:
        return json.dumps(_failure("File undo result exceeded its byte limit."),
                          sort_keys=True, separators=(",", ":"))
    return encoded.decode("utf-8")


def _workspace_path(value, *, root=WORKSPACE_ROOT):
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > MAX_PATH_BYTES:
        raise ValueError("Use one bounded workspace-relative path.")
    candidate = Path(value)
    if candidate.is_absolute():
        raise ValueError("Use a workspace-relative path.")
    root = root.resolve()
    target = (root / candidate).resolve()
    if not target.is_relative_to(root):
        raise ValueError("The path leaves the workspace.")
    return target


def _working_dir(manager, target, *, root=WORKSPACE_ROOT):
    root = root.resolve()
    workdir = Path(manager.get_working_dir_for_path(str(target))).resolve()
    if not workdir.is_relative_to(root):
        raise ValueError("The checkpoint directory leaves the workspace.")
    return workdir


def _checkpoint(manager, workdir, value):
    if not isinstance(value, str) or not value or len(value) > 64:
        raise ValueError("Use one checkpoint hash returned by list.")
    matches = [item for item in manager.list_checkpoints(str(workdir))
               if item.get("hash", "").startswith(value)]
    if len(matches) != 1:
        raise ValueError("The checkpoint is missing or ambiguous. List checkpoints again.")
    return matches[0]["hash"]


def _limited_paths(values):
    values = [value for value in values if isinstance(value, str)]
    return {"paths": values[:MAX_REPORTED_PATHS],
            "omitted": max(0, len(values) - MAX_REPORTED_PATHS)}


def _preview(manager, workdir, checkpoint):
    """The diff the member confirms. Which files a safe restore keeps is known only
    after it runs, so the restore reports them (ADR 0232 decision 3)."""
    diff = manager.diff(str(workdir), checkpoint)
    if not diff.get("success"):
        raise ValueError("The checkpoint diff is unavailable.")
    raw_diff = diff.get("diff", "") if isinstance(diff.get("diff"), str) else ""
    diff_bytes = raw_diff.encode("utf-8")
    shown = diff_bytes[:MAX_DIFF_BYTES].decode("utf-8", errors="ignore")
    state = {
        "checkpoint": checkpoint,
        "stat": diff.get("stat", ""),
        "diff_sha256": hashlib.sha256(diff_bytes).hexdigest(),
    }
    confirmation = hashlib.sha256(json.dumps(
        state, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return state, {
        "stat": state["stat"], "diff": shown,
        "diff_truncated": len(diff_bytes) > MAX_DIFF_BYTES,
        "confirmation": confirmation,
    }


def _agent_writes_recorded(manager, workdir, checkpoint):
    """Whether Hermes recorded its own writes here. Without that record its safe restore
    falls back to a full restore, which would overwrite the member's edits."""
    plan_for = getattr(manager, "_safe_restore_plan", None) or manager.safe_restore_plan
    plan = plan_for(str(workdir), checkpoint)
    if not plan.get("success"):
        raise ValueError("The safe restore plan is unavailable.")
    return not plan.get("ledger_empty", False)


def _limits():
    from tools.checkpoint_manager import DEFAULT_EXCLUDES
    return {
        "max_checkpoints": MAX_SNAPSHOTS,
        "max_store_bytes": MAX_TOTAL_SIZE_MB * 1024 * 1024,
        "max_file_bytes": MAX_FILE_SIZE_MB * 1024 * 1024,
        "excluded_patterns": list(DEFAULT_EXCLUDES),
    }


def bounded_file_undo(arguments, *, manager=None, root=WORKSPACE_ROOT):
    """List, preview, or safely restore agent-authored workspace file changes."""
    if manager is None:
        from .turn_scope import current
        manager = getattr(current(), "checkpoints", None)
    if manager is None or not getattr(manager, "enabled", False):
        return _json(_failure("File checkpoints are unavailable."))
    if not isinstance(arguments, dict) or "action" not in arguments:
        return _json(_failure("File undo requires an action."))
    action = arguments.get("action")
    allowed = ({"action", "path"} if action == "list" else
               {"action", "path", "checkpoint"} if action == "preview" else
               {"action", "path", "checkpoint", "confirmation"} if action == "restore" else set())
    if not allowed or set(arguments) - allowed or set(arguments) != allowed:
        return _json(_failure("Use list, preview, or restore with exactly its required fields."))
    try:
        target = _workspace_path(arguments["path"], root=root)
        workdir = _working_dir(manager, target, root=root)
        if action == "list":
            try:
                from tools.checkpoint_maintenance import store_status
            except ImportError:  # Hermes 0.21.5 on the 24.04 image (seams.FALLBACKS).
                from tools.checkpoint_manager import store_status
            checkpoints = manager.list_checkpoints(str(workdir))[:MAX_SNAPSHOTS]
            if not checkpoints and _unreadable_project_ref(workdir):
                return _json(_failure("The project's checkpoint history is unavailable."))
            status = store_status()
            gap = getattr(manager, "checkpoint_gap", lambda _workdir: None)(workdir)
            return _json({
                "success": True, "action": "list",
                "directory": str(workdir.relative_to(root.resolve())) or ".",
                "checkpoints": [{key: item.get(key) for key in (
                    "hash", "short_hash", "timestamp", "reason", "files_changed",
                    "insertions", "deletions")} for item in checkpoints],
                "store_bytes": status.get("total_size_bytes", 0),
                **({"checkpoint_gap": gap} if gap else {}),
                "limits": _limits(), "external_effects_undone": False,
            })
        checkpoint = _checkpoint(manager, workdir, arguments["checkpoint"])
        state, preview = _preview(manager, workdir, checkpoint)
        if action == "preview":
            return _json({"success": True, "action": "preview",
                          "checkpoint": checkpoint, **preview,
                          "limits": _limits(), "external_effects_undone": False})
        confirmation = arguments.get("confirmation")
        if not isinstance(confirmation, str) or confirmation != preview["confirmation"]:
            return _json(_failure(
                "The workspace changed or was not previewed. Preview again before restoring."))
        if not _agent_writes_recorded(manager, workdir, checkpoint):
            return _json(_failure(
                "No agent-write record is available, so restore will not overwrite uncertain files."))
        restored = manager.restore(str(workdir), checkpoint, safe=True)
        if restored.get("durability_unconfirmed"):
            return _json(_failure(
                "The restore may have changed files, but workspace durability is unconfirmed."))
        if not restored.get("success"):
            return _json(_failure("The checkpoint restore failed."))
        return _json({
            "success": True, "action": "restore", "checkpoint": checkpoint,
            "restored_files": _limited_paths(restored.get("restored_files", [])),
            "skipped_user_edits": _limited_paths(restored.get("skipped_user_edits", [])),
            "skipped_oversize": _limited_paths(restored.get("skipped_oversize", [])),
            "failed_deletes": _limited_paths(restored.get("failed_deletes", [])),
            "message": "Restored eligible guest workspace files only. External effects and VM state were not changed.",
            "external_effects_undone": False,
        })
    except ValueError as error:
        return _json(_failure(str(error)))
    except (OSError, UnicodeError, TypeError):
        return _json(_failure("The file checkpoint request is invalid or unavailable."))


class WorkspaceCheckpointManager:
    """Constrain the pinned manager to the workspace while allowing its HOME root."""

    def __init__(self, manager, *, root=WORKSPACE_ROOT):
        self._manager = manager
        self._root = root.resolve()

    def __getattr__(self, name):
        return getattr(self._manager, name)

    def _too_large(self, directory):
        """Whether Hermes's `_take` refuses `directory` for its file count."""
        from tools.checkpoint_manager import _MAX_FILES, _dir_file_count
        return _dir_file_count(str(directory)) > _MAX_FILES

    def get_working_dir_for_path(self, file_path):
        """Hermes's root, or the file's own folder when that root is too large.

        Once the home folder is a checkpoint root, Hermes resolves every folder
        under it to home. A root over the file limit gets no checkpoint, so the
        narrower folder is the only one that can.
        """
        workdir = self._manager.get_working_dir_for_path(file_path)
        path = Path(file_path).expanduser().resolve()
        folder = path if path.is_dir() else path.parent
        if (folder == Path(workdir) or not folder.is_relative_to(self._root)
                or not self._too_large(workdir)):
            return workdir
        return str(folder)

    def checkpoint_gap(self, workdir):
        """Why the listed checkpoints may miss the latest change, or None."""
        since = _gap_since(workdir)
        if self._too_large(workdir):
            from tools.checkpoint_manager import _MAX_FILES
            return {"reason": "file-limit", "since": since, "message": (
                f"This folder holds more than {_MAX_FILES} files, so no checkpoint is saved here. "
                "Changes after the last listed checkpoint cannot be undone.")}
        if since is None:
            return None
        return {"reason": "not-saved", "since": since, "message": (
            "No checkpoint was saved before the last change here. "
            "Changes after the last listed checkpoint may not be undone.")}

    def _unchanged(self, target):
        """Whether a refused snapshot had nothing new to save."""
        try:
            checkpoints = self._manager.list_checkpoints(str(target))
            if not checkpoints:
                return False
            diff = self._manager.diff(str(target), checkpoints[0]["hash"])
        except Exception:
            return False
        return bool(diff.get("success")) and not diff.get("diff")

    def ensure_checkpoint(self, working_dir, reason="auto"):
        target = Path(working_dir).resolve()
        if not target.is_relative_to(self._root):
            return False
        manager = self._manager
        if not manager.enabled:
            return False
        if shutil.which("git") is None or str(target) in manager._checkpointed_dirs:
            return False
        # Hermes marks a directory as checkpointed before trying to snapshot it.
        # A file tool may resolve a new project before its directory exists; that
        # failed attempt must not suppress a later snapshot in the same turn.
        if not target.is_dir():
            return False
        if self._too_large(target):
            _note_gap(target)
            return False
        try:
            try:
                from tools.checkpoint_manager import _resolve_checkpoint_base
                from tools.checkpoint_pruning import store_lock
            except ImportError:  # Hermes 0.21.5 has no store lock (seams.FALLBACKS).
                taken = manager._take(str(target), reason)
            else:
                # As Hermes's own ensure_checkpoint: one store operation at a time.
                with store_lock(_resolve_checkpoint_base()):
                    taken = manager._take(str(target), reason)
        except Exception:
            taken = False
        if taken or self._unchanged(target):
            _clear_gap(target)
        else:
            _note_gap(target)
        if taken:
            try:
                _sync_workspace(self._root)
            except (OSError, AttributeError):
                logger.warning("Workspace checkpoint durability could not be confirmed.")
                return False
            manager._checkpointed_dirs.add(str(target))
        return taken

    def record_agent_write(self, file_path):
        self._manager.record_agent_write(file_path)
        _sync_workspace(self._root)

    def restore(self, working_dir, checkpoint, safe=False):
        result = self._manager.restore(working_dir, checkpoint, safe=safe)
        if result.get("success"):
            try:
                _sync_workspace(self._root)
            except (OSError, AttributeError):
                logger.warning("Workspace restore durability could not be confirmed.")
                return {"success": False, "durability_unconfirmed": True}
        return result


def bind_checkpoint_manager(manager):
    """The file undo manager of one turn; the turn's scope holds it (ADR 0300)."""
    return WorkspaceCheckpointManager(manager)


def install_file_undo_tool():
    from tools.registry import registry
    from .protocol import LOCAL_TOOL_DECLARATIONS

    declaration = next(copy.deepcopy(item["function"])
                       for item in LOCAL_TOOL_DECLARATIONS
                       if item["function"]["name"] == "file_undo")
    registry.register(
        name="file_undo", toolset=FILE_UNDO_TOOLSET, schema=declaration,
        handler=lambda args, **_kw: bounded_file_undo(args),
        description=declaration["description"],
    )
