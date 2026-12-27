"""Memory v2 primitives: observation inbox, optimistic topic splices, and budgeted manifest.

Keeps prompt memory bounded via a two-tier `MEMORY.md` manifest (3/4 budget for
titled summaries, remaining budget for compact filename slugs + omitted count),
decouples concurrent capture from consolidation via an atomic inbox with bounded
deferral archival, and guards topic writes with `base_hash` optimistic concurrency.
"""
from dataclasses import dataclass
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


class _MemoryConflictError(RuntimeError):
    """Raised when an optimistic topic splice sees a missing/stale `base_hash`."""


@dataclass(frozen=True)
class _TopicSummary:
    slug: str
    title: str
    summary: str
    filename: str


def _content_sha256(text: str) -> str:
    """Return the lowercase hex SHA-256 digest of UTF-8 `text`."""
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{path.name}.', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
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
    count_only = output.rstrip('\n') + f'\n(+{len(remaining)} more)'
    if len(count_only.encode('utf-8')) <= byte_budget:
        return count_only
    return output.rstrip('\n')[:byte_budget]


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

    def list_pending(self) -> list[dict]:
        if not self.inbox_dir.is_dir():
            return []
        entries = []
        for path in sorted(self.inbox_dir.glob('*.json')):
            try:
                entries.append(json.loads(path.read_text(encoding='utf-8')))
            except (OSError, ValueError):
                continue
        return entries

    def defer(self, obs_id: str, reason: str, *, counted: bool = True) -> dict:
        path = self._entry_path(obs_id)
        if not path.exists():
            raise FileNotFoundError(f'Observation not found: {obs_id}')
        record = json.loads(path.read_text(encoding='utf-8'))
        if counted:
            record['deferrals'] = int(record.get('deferrals', 0)) + 1
        record['last_defer_reason'] = reason
        encoded = json.dumps(record, sort_keys=True, ensure_ascii=False)
        if counted and record['deferrals'] >= _MAX_NOTE_DEFERRALS:
            self.archived_dir.mkdir(parents=True, exist_ok=True)
            _atomic_write(self.archived_dir / path.name, encoded)
            path.unlink()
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
        """Apply an optimistic topic splice and consume `obs_id` on success."""
        new_hash = _apply_topic_splice(topic_path, base_hash=base_hash, new_content=new_content)
        self.consume(obs_id)
        return new_hash


def _apply_topic_splice(path: Path, *, base_hash: str | None, new_content: str) -> str:
    """Atomically write `new_content` to `path` if `base_hash` matches current bytes."""
    target = Path(path)
    if base_hash is None:
        if target.exists():
            raise _MemoryConflictError(f'Topic already exists: {target}')
    else:
        if not target.exists():
            raise _MemoryConflictError(f'Topic disappeared before splice: {target}')
        current_hash = _content_sha256(target.read_text(encoding='utf-8'))
        if current_hash != base_hash:
            raise _MemoryConflictError(
                f'Stale base_hash for {target}: expected {base_hash[:12]}, got {current_hash[:12]}'
            )
    _atomic_write(target, new_content)
    return _content_sha256(new_content)
