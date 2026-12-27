"""Searchable Markdown compaction transcripts with an incremental index.

Evicted conversation segments are persisted to `segment_NNN.md` files capped at
5 MiB (aligned with grep file-size limits) alongside an `INDEX.md` summary
table, letting agents search earlier details on demand after compaction.
"""
from collections import Counter
from dataclasses import dataclass
import fcntl
import os
from pathlib import Path
import re
import tempfile

_MAX_SEGMENT_BYTES = 5 * 1024 * 1024
_INDEX_FILENAME = 'INDEX.md'
_SEGMENT_RE = re.compile(r'^segment_(\d{3,})\.md$')
_KEYWORD_RE = re.compile(r'[A-Za-z0-9_./-]{4,}')
_STOPWORDS = frozenset({
    'this', 'that', 'with', 'from', 'have', 'were', 'been', 'will', 'your',
    'what', 'when', 'where', 'which', 'there', 'their', 'about', 'would',
    'could', 'should', 'into', 'than', 'then', 'them', 'they', 'some', 'more',
    'just', 'also', 'only', 'make', 'made', 'like', 'user', 'assistant', 'turn',
    'true', 'false', 'none', 'null',
})


@dataclass(frozen=True)
class _SegmentMetadata:
    segment_number: int
    filename: str
    turns: int
    byte_size: int
    keywords: tuple[str, ...]


def _extract_keywords(messages: list[dict], *, limit: int = 8) -> tuple[str, ...]:
    """Deterministically pick top paths, identifiers, and significant words."""
    counts: Counter[str] = Counter()
    for message in messages:
        content = message.get('content')
        if not isinstance(content, str):
            continue
        for token in _KEYWORD_RE.findall(content):
            cleaned = token.strip('.,:;()[]{}"\'`')
            low = cleaned.lower()
            if len(cleaned) < 4 or low in _STOPWORDS or cleaned.isdigit():
                continue
            counts[cleaned] += 1
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return tuple(word for word, _ in ranked[:limit])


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


def _next_segment_number(directory: Path) -> int:
    if not directory.is_dir():
        return 1
    highest = 0
    for entry in directory.iterdir():
        match = _SEGMENT_RE.match(entry.name)
        if match is not None:
            highest = max(highest, int(match.group(1)))
    return highest + 1


def _render_segment(messages: list[dict], *, segment_number: int, max_bytes: int) -> tuple[str, int]:
    header = f'# Compaction Segment {segment_number:03d}\n\n'
    parts = [header]
    turn_idx = 0
    for message in messages:
        role = str(message.get('role') or 'message').upper()
        if role == 'USER':
            turn_idx += 1
        elif turn_idx == 0:
            turn_idx = 1
        content = message.get('content', '')
        body = content if isinstance(content, str) else str(content)
        parts.append(f'### Turn {turn_idx} ({role})\n\n{body}\n\n')
    text = ''.join(parts)
    encoded = text.encode('utf-8')
    if len(encoded) > max_bytes:
        note = f'\n\n[Transcript truncated at {max_bytes} byte cap]\n'
        note_bytes = note.encode('utf-8')
        if len(note_bytes) >= max_bytes:
            text = encoded[:max(0, max_bytes)].decode('utf-8', errors='ignore')
        else:
            keep = max_bytes - len(note_bytes)
            text = encoded[:keep].decode('utf-8', errors='ignore') + note
    return text, turn_idx


def _update_index(directory: Path, meta: _SegmentMetadata) -> None:
    index_path = directory / _INDEX_FILENAME
    lock_path = directory / '.index.lock'
    row = f"| {meta.segment_number:03d} | {meta.filename} | {meta.turns} | {meta.byte_size} | {', '.join(meta.keywords)} |\n"
    header = (
        '# Compaction Transcript Index\n\n'
        '| Segment | File | Turns | Bytes | Keywords |\n'
        '| --- | --- | --- | --- | --- |\n'
    )
    lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        if index_path.exists():
            existing = index_path.read_text(encoding='utf-8')
            prefix = existing if existing.endswith('\n') else existing + '\n'
            lines = [line for line in prefix.splitlines(keepends=True)
                     if not line.startswith(f'| {meta.segment_number:03d} |')]
            updated = ''.join(lines) + row
        else:
            updated = header + row
        _atomic_write(index_path, updated)
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lock_fd)


def _claim_segment_file(target_dir: Path, segment_number: int | None) -> tuple[int, str, int]:
    """Atomically claim `segment_NNN.md` with `O_CREAT | O_EXCL` so concurrent writers never collide."""
    if segment_number is not None:
        if type(segment_number) is not int or segment_number < 1:
            raise ValueError(f'segment_number must be an integer >= 1, got {segment_number!r}')
        filename = f'segment_{segment_number:03d}.md'
        path = target_dir / filename
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        return segment_number, filename, fd
    number = _next_segment_number(target_dir)
    while True:
        filename = f'segment_{number:03d}.md'
        path = target_dir / filename
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            return number, filename, fd
        except FileExistsError:
            number += 1


def write_compaction_segment(
    directory: Path,
    messages: list[dict],
    *,
    segment_number: int | None = None,
    max_bytes: int = _MAX_SEGMENT_BYTES,
) -> _SegmentMetadata:
    """Persist compacted `messages` as `segment_NNN.md` and update `INDEX.md`."""
    if max_bytes < 0:
        raise ValueError(f'max_bytes must be >= 0, got {max_bytes!r}')
    target_dir = Path(directory)
    target_dir.mkdir(parents=True, exist_ok=True)
    # Extract keywords before claiming the file so errors never leave empty segments behind.
    keywords = _extract_keywords(messages)
    number, filename, fd = _claim_segment_file(target_dir, segment_number)
    try:
        rendered, turns = _render_segment(messages, segment_number=number, max_bytes=max_bytes)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            fd = -1
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(target_dir / filename)
        except OSError:
            pass
        raise
    meta = _SegmentMetadata(
        segment_number=number,
        filename=filename,
        turns=turns,
        byte_size=len(rendered.encode('utf-8')),
        keywords=keywords,
    )
    _update_index(target_dir, meta)
    return meta


def transcript_hint(meta: _SegmentMetadata, *, root_label: str = 'compaction') -> str:
    """Return a concise model-facing pointer to a persisted compaction segment."""
    return (
        f'Full evicted turns saved to {root_label}/{meta.filename} '
        f'(index: {root_label}/{_INDEX_FILENAME}); search with search_files '
        f'if you need exact earlier output.'
    )
