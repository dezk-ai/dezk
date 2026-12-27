"""Machine-local advisory file locking for concurrent guest tool mutations.

ADR 0300 allows one guest tool runner to serve multiple turns concurrently on
separate threads, and background jobs share `/run/workspace/home` with live
turns. Acquiring deterministic per-path `flock` locks in `/tmp` around
checkpointing and file mutation prevents interleaved checkpoints and clobbered
writes without calling `realpath()` on potentially stalled mounts.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import re
import stat
import time

DEFAULT_LOCK_TIMEOUT = 10.0
DEFAULT_POLL_INTERVAL = 0.02

_APPLY_PATCH_HEADER = re.compile(
    r'^\*\*\*\s+(?:Update File|Add File|Delete File|Move to):\s*(.+?)\s*$',
    re.MULTILINE,
)
_UNIFIED_DIFF_HEADER = re.compile(
    r'^(?:---|\+\+\+)\s+(?:[ab]/)?([^\t\r\n]+)',
    re.MULTILINE,
)


class FileLockError(RuntimeError):
    """Raised when the advisory lock directory or lock file is unsafe or unusable."""


class FileLockTimeout(FileLockError):
    """Raised when an advisory file lock cannot be acquired before the deadline."""


def default_lock_dir() -> Path:
    """Return the machine-local lock directory keyed by effective UID."""
    return Path(f'/tmp/dezk-file-lock-{os.geteuid()}')


def _ensure_lock_dir(lock_dir: Path) -> Path:
    """Create and validate that `lock_dir` is a real directory owned by us."""
    if not lock_dir.exists() and not lock_dir.is_symlink():
        try:
            lock_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as exc:
            raise FileLockError(f'Unable to create lock directory {lock_dir}: {exc}') from exc
    try:
        info = os.lstat(lock_dir)
    except OSError as exc:
        raise FileLockError(f'Unable to stat lock directory {lock_dir}: {exc}') from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise FileLockError(f'Lock directory is not a real directory: {lock_dir}')
    if info.st_uid != os.geteuid():
        raise FileLockError(f'Lock directory is not owned by uid {os.geteuid()}: {lock_dir}')
    return lock_dir


def path_lock_key(path: str | os.PathLike, *, base_dir: str | os.PathLike | None = None) -> str:
    """Hash a path string resolved against `base_dir` (lexical, no `realpath` I/O).

    Relative paths are resolved against `base_dir` (defaulting to `$HOME` or
    `/run/workspace/home`) so `src/a.py`, `a/src/a.py`, and
    `/run/workspace/home/src/a.py` share one lock key.
    """
    expanded = os.path.expanduser(str(path))
    if not os.path.isabs(expanded):
        base = str(base_dir) if base_dir is not None else os.environ.get('HOME', '/run/workspace/home')
        normalized = os.path.normpath(os.path.join(base, expanded))
    else:
        normalized = os.path.normpath(expanded)
    return hashlib.sha256(normalized.encode('utf-8')).hexdigest()


def _dedupe(paths: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    result: list[str] = []
    for raw in paths:
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip()
        if not cleaned or cleaned == '/dev/null' or cleaned in seen:
            continue
        seen.add(cleaned)
        result.append(cleaned)
    return tuple(result)


def extract_mutation_paths(tool_name: str, arguments: dict) -> tuple[str, ...]:
    """Extract deduplicated target paths for `write_file` or `patch` arguments."""
    if not isinstance(arguments, dict):
        return ()
    found: list[str] = []
    for key in ('path', 'file_path'):
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            found.append(value)
    if tool_name == 'patch':
        for key in ('patch', 'diff', 'content'):
            text = arguments.get(key)
            if not isinstance(text, str) or not text:
                continue
            found.extend(_APPLY_PATCH_HEADER.findall(text))
            found.extend(_UNIFIED_DIFF_HEADER.findall(text))
    return _dedupe(found)


def _unlock_and_close(fds: list[int]) -> None:
    for fd in reversed(fds):
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


@contextmanager
def file_mutation_lock(
    paths,
    *,
    timeout: float = DEFAULT_LOCK_TIMEOUT,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    lock_dir: Path | None = None,
):
    """Acquire non-blocking polled exclusive locks for `paths` in sorted key order."""
    deduped = _dedupe(list(paths)) if paths is not None else ()
    if not deduped:
        yield
        return

    directory = _ensure_lock_dir(Path(lock_dir) if lock_dir is not None else default_lock_dir())
    ordered_keys = sorted({path_lock_key(path) for path in deduped})
    deadline = time.monotonic() + max(0.0, timeout)
    acquired_fds: list[int] = []

    try:
        for key in ordered_keys:
            lock_path = directory / f'{key}.lock'
            try:
                fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            except OSError as exc:
                raise FileLockError(f'Unable to open lock file {lock_path}: {exc}') from exc
            locked = False
            try:
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        locked = True
                        break
                    except BlockingIOError:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise FileLockTimeout(
                                f'Timed out waiting for advisory file lock ({key[:12]})'
                            ) from None
                        time.sleep(min(poll_interval, remaining))
                acquired_fds.append(fd)
            except BaseException:
                if not locked:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                raise
        yield
    finally:
        _unlock_and_close(acquired_fds)
