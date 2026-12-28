"""Memory v2 primitives: observation inbox, optimistic topic splices, and budgeted manifest.

Keeps prompt memory bounded via a two-tier `MEMORY.md` manifest (3/4 budget for
titled summaries, remaining budget for compact filename slugs + omitted count),
decouples concurrent capture from consolidation via an atomic inbox with bounded
deferral archival, and guards topic writes with `base_hash` optimistic concurrency.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

_DEFAULT_MANIFEST_BYTES = 8192
_DETAILED_BUDGET_NUMERATOR = 3
_DETAILED_BUDGET_DENOMINATOR = 4
_MAX_NOTE_DEFERRALS = 3
_MAX_OBSERVATION_BYTES = 64 * 1024


class _MemoryConflictError(RuntimeError):
    """Raised when an optimistic topic splice sees a missing/stale `base_hash`."""


@dataclass(frozen=True)
class _TopicSummary:
    slug: str
    title: str
    summary: str
    filename: str


def _content_sha256(data: str | bytes) -> str:
    """Return the lowercase hex SHA-256 digest of raw bytes (or UTF-8 encoded `data`)."""
    raw = data if isinstance(data, bytes) else data.encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


@contextmanager
def _file_lock(lock_path: Path):
    """Acquire an exclusive sidecar `fcntl.flock` without following symlinks."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _atomic_write(path: Path, text: str, *, exclusive: bool = False) -> None:
    """Write `text` verbatim (`newline=''`) via temp file + fsync + replace/link."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{path.name}.', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if exclusive:
            os.link(tmp_name, path)
            os.unlink(tmp_name)
        else:
            os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_topic_summaries(topics_dir: Path) -> list[_TopicSummary]:
    """Read regular `.md` topic files in `topics_dir` into lightweight summaries."""
    root = Path(topics_dir)
    if not root.is_dir() or root.is_symlink():
        return []
    summaries: list[_TopicSummary] = []
    for path in sorted(root.glob('*.md')):
        try:
            info = path.lstat()
        except OSError:
            continue
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            continue
        try:
            text = path.read_text(encoding='utf-8')
        except (OSError, UnicodeError):
            continue
        title = path.stem.replace('-', ' ').replace('_', ' ').title()
        summary = ''
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith('# '):
                title = stripped[2:].strip() or title
            elif not summary:
                summary = stripped[:160]
                break
        summaries.append(_TopicSummary(slug=path.stem, title=title, summary=summary, filename=path.name))
    return summaries


def render_manifest(topics: list[_TopicSummary], *, byte_budget: int = _DEFAULT_MANIFEST_BYTES) -> str:
    """Render a two-tier `MEMORY.md` manifest strictly within `byte_budget` UTF-8 bytes."""
    if not topics or byte_budget <= 0:
        return ''
    detail_budget = byte_budget * _DETAILED_BUDGET_NUMERATOR // _DETAILED_BUDGET_DENOMINATOR
    detailed_lines: list[str] = []
    used_detail = 0
    remaining: list[_TopicSummary] = []

    for topic in topics:
        line = f'- **{topic.title}** ({topic.filename}): {topic.summary}\n'
        size = len(line.encode('utf-8'))
        if not remaining and used_detail + size <= detail_budget:
            detailed_lines.append(line)
            used_detail += size
        else:
            remaining.append(topic)

    output = ''.join(detailed_lines)
    if not remaining:
        return output.rstrip('\n')

    prefix = '\nMore topics: ' if detailed_lines else 'More topics: '
    shown: list[str] = []
    for idx, topic in enumerate(remaining):
        candidate_shown = shown + [topic.filename]
        leftover = len(remaining) - (idx + 1)
        tail = f' (+{leftover} more)' if leftover > 0 else ''
        candidate = output.rstrip('\n') + prefix + ', '.join(candidate_shown) + tail
        if len(candidate.encode('utf-8')) <= byte_budget:
            shown = candidate_shown
        else:
            break

    if shown:
        leftover = len(remaining) - len(shown)
        tail = f' (+{leftover} more)' if leftover > 0 else ''
        return output.rstrip('\n') + prefix + ', '.join(shown) + tail

    # Even a single filename did not fit alongside the detailed section; emit count only if it fits.
    sep = '\n' if detailed_lines else ''
    count_only = output.rstrip('\n') + f'{sep}(+{len(remaining)} more)'
    if len(count_only.encode('utf-8')) <= byte_budget:
        return count_only
    return output.rstrip('\n').encode('utf-8')[:byte_budget].decode('utf-8', 'ignore')


class ObservationInbox:
    """Crash-recoverable atomic observation inbox with bounded deferral archival."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.inbox_dir = self.root / 'observations' / '_inbox'
        self.archived_dir = self.root / 'observations' / '_archived'

    def _entry_path(self, obs_id: str) -> Path:
        if not obs_id or '/' in obs_id or '\\' in obs_id or '..' in obs_id:
            raise ValueError(f'Invalid observation id: {obs_id!r}')
        return self.inbox_dir / f'{obs_id}.json'

    def capture(self, obs_id: str, payload: dict) -> Path:
        path = self._entry_path(obs_id)
        record = {
            'obs_id': obs_id,
            'payload': payload,
            'deferrals': 0,
            'last_defer_reason': None,
        }
        _atomic_write(path, json.dumps(record, sort_keys=True, ensure_ascii=False))
        return path

    def _confined_topic_path(self, topic_path: Path) -> Path:
        raw = Path(topic_path)
        if '..' in raw.parts:
            raise ValueError(f'Topic path must not contain parent traversal: {topic_path!r}')
        topics_root = (self.root / 'topics').resolve()
        candidate = raw if raw.is_absolute() else (topics_root / raw.name if raw.parent == Path('.') else topics_root / raw)
        resolved = candidate.resolve(strict=False)
        if resolved.parent != topics_root or resolved.suffix != '.md' or not resolved.stem:
            raise ValueError(f'Topic path must be a direct .md child of {topics_root}: {topic_path!r}')
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            pass
        else:
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                raise ValueError(f'Topic path must be a regular file: {topic_path!r}')
        return resolved

    def _archive_record(self, obs_id: str, encoded: str) -> Path:
        self.archived_dir.mkdir(parents=True, exist_ok=True)
        attempt = 0
        while True:
            name = f'{obs_id}.json' if attempt == 0 else f'{obs_id}.{attempt}.json'
            dest = self.archived_dir / name
            try:
                _atomic_write(dest, encoded, exclusive=True)
                return dest
            except FileExistsError:
                attempt += 1

    def list_pending(self) -> list[dict]:
        try:
            dir_info = self.inbox_dir.lstat()
        except OSError:
            return []
        if stat.S_ISLNK(dir_info.st_mode) or not stat.S_ISDIR(dir_info.st_mode):
            return []
        try:
            dir_fd = os.open(self.inbox_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            return []
        entries = []
        try:
            for name in sorted(os.listdir(dir_fd)):
                if not name.endswith('.json') or name.startswith('.'):
                    continue
                try:
                    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=dir_fd)
                except OSError:
                    continue
                try:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_OBSERVATION_BYTES:
                        os.close(fd)
                        continue
                except OSError:
                    os.close(fd)
                    continue
                try:
                    with os.fdopen(fd, 'r', encoding='utf-8') as handle:
                        raw = handle.read(_MAX_OBSERVATION_BYTES + 1)
                    if len(raw.encode('utf-8')) <= _MAX_OBSERVATION_BYTES:
                        entries.append(json.loads(raw))
                except (OSError, ValueError):
                    continue
        finally:
            os.close(dir_fd)
        return entries

    def defer(self, obs_id: str, reason: str, *, counted: bool = True) -> dict:
        path = self._entry_path(obs_id)
        lock_path = self.inbox_dir / f'.{obs_id}.lock'
        with _file_lock(lock_path):
            if not path.exists():
                raise FileNotFoundError(f'Observation not found: {obs_id}')
            record = json.loads(path.read_text(encoding='utf-8'))
            if counted:
                record['deferrals'] = int(record.get('deferrals', 0)) + 1
            record['last_defer_reason'] = reason
            encoded = json.dumps(record, sort_keys=True, ensure_ascii=False)
            if counted and record['deferrals'] >= _MAX_NOTE_DEFERRALS:
                self._archive_record(obs_id, encoded)
                path.unlink(missing_ok=True)
                return {**record, 'archived': True}
            _atomic_write(path, encoded)
            return {**record, 'archived': False}

    def consume(self, obs_id: str) -> bool:
        path = self._entry_path(obs_id)
        if not path.exists():
            return False
        path.unlink()
        return True

    def consolidate_topic(self, obs_id: str, topic_path: Path, *, base_hash: str | None, new_content: str) -> str:
        """Apply a confined optimistic topic splice and consume `obs_id` on success."""
        target = self._confined_topic_path(topic_path)
        new_hash = _apply_topic_splice(target, base_hash=base_hash, new_content=new_content)
        self.consume(obs_id)
        return new_hash


def _apply_topic_splice(path: Path, *, base_hash: str | None, new_content: str) -> str:
    """Atomically write `new_content` to `path` under a sidecar flock if `base_hash` matches current bytes."""
    target = Path(path)
    lock_path = target.parent / f'.{target.name}.lock'
    with _file_lock(lock_path):
        if base_hash is None:
            try:
                _atomic_write(target, new_content, exclusive=True)
            except FileExistsError:
                raise _MemoryConflictError(f'Topic already exists: {target}') from None
            return _content_sha256(new_content)
        try:
            current_bytes = target.read_bytes()
        except FileNotFoundError:
            raise _MemoryConflictError(f'Topic disappeared before splice: {target}') from None
        current_hash = _content_sha256(current_bytes)
        if current_hash != base_hash:
            raise _MemoryConflictError(
                f'Stale base_hash for {target}: expected {base_hash[:12]}, got {current_hash[:12]}'
            )
        _atomic_write(target, new_content)
        return _content_sha256(new_content)
