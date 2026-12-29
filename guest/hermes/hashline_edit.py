"""Hashline-anchored atomic edits, Unicode confusable matching, and fuzzy sequence search.

Provides compact per-line hash anchors (`LINE:HASH→content`) so model edits can
validate against a pre-edit snapshot, recover from small line shifts, fall back
to narrow typography-only confusable normalization and 4-pass fuzzy sequence
matching when an optional `expected` snippet is supplied, reject copy-pasted
anchor prefixes, and plan a minimal unique `(old_string, new_string)` patch for
Hermes's own `patch` tool (preserving Hermes's hook gate and write guards).
"""
import copy
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

from . import turn_scope
from .protocol import canonical_json

_ANCHOR_RE = re.compile(r'^(\d+):([0-9a-f]{6})$')
_ANCHOR_PREFIX_IN_CONTENT_RE = re.compile(r'^\s*\d+:[0-9a-f]{6}(?::[0-9a-f]{6})?→', re.MULTILINE)
_HERMES_LINE_PREFIX_RE = re.compile(r'^\s*(\d+)\|')
_VALID_OPS = frozenset({'replace', 'insert_after', 'delete'})

_CONFUSABLE_MAP = {
    '\u2018': "'",   # left single quotation mark
    '\u2019': "'",   # right single quotation mark
    '\u201c': '"',   # left double quotation mark
    '\u201d': '"',   # right double quotation mark
    '\u2014': '-',   # em dash
    '\u2013': '-',   # en dash
    '\u00a0': ' ',   # non-breaking space
    '\u2026': '...', # horizontal ellipsis
}


class HashlineError(ValueError):
    """Structured error raised when hashline anchor validation or application fails."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class _HashlineEdit:
    """One atomic edit anchored against the pre-edit snapshot."""

    start_anchor: str
    end_anchor: str | None = None
    replacement: str = ''
    op: str = 'replace'
    expected: str | None = None


def _line_hash(line: str) -> str:
    """Return a deterministic 6-character lowercase hex hash for a line's content."""
    return hashlib.blake2s(line.rstrip('\r').encode('utf-8'), digest_size=3).hexdigest()


def _split_lines_preserving_newline(text: str) -> tuple[list[str], bool]:
    """Split on `\\n` only, preserving `\\r` endings and Unicode line separators."""
    if not text:
        return [], False
    had_trailing_nl = text.endswith('\n')
    lines = text.split('\n')
    if had_trailing_nl:
        lines.pop()
    return lines, had_trailing_nl


def _strip_hermes_line_numbers(lines: list[str], *, start_line: int) -> tuple[list[str], int]:
    """Strip consecutive Hermes `read_file` line prefixes (`     N|content`) when present.

    Requires every non-empty line to carry a consecutive line number prefix so
    raw files that merely contain `1|...` are left unchanged.
    """
    if not lines:
        return lines, start_line
    parsed_nums: list[int | None] = []
    stripped: list[str] = []
    for line in lines:
        body = line.rstrip('\r')
        if not body:
            parsed_nums.append(None)
            stripped.append(line)
            continue
        match = _HERMES_LINE_PREFIX_RE.match(body)
        if match is None:
            return lines, start_line
        parsed_nums.append(int(match.group(1)))
        stripped.append(body[match.end():])
    numbered = [n for n in parsed_nums if n is not None]
    if not numbered:
        return lines, start_line
    expected_num = numbered[0]
    for num in parsed_nums:
        if num is None:
            expected_num += 1
            continue
        if num != expected_num:
            return lines, start_line
        expected_num += 1
    return stripped, numbered[0]


def format_hashlines(text: str, *, start_line: int = 1, strip_prefixes: bool = False) -> str:
    """Render `text` with `LINE:HASH→` prefixes starting at `start_line`."""
    lines, _ = _split_lines_preserving_newline(text)
    if strip_prefixes:
        lines, start_line = _strip_hermes_line_numbers(lines, start_line=start_line)
    return '\n'.join(f'{start_line + idx}:{_line_hash(line)}→{line.rstrip(chr(13))}' for idx, line in enumerate(lines))


def _parse_anchor(anchor: str) -> tuple[int, str]:
    """Parse a `LINE:HASH` anchor string into `(1-indexed line, 6-char hex hash)`."""
    if not isinstance(anchor, str):
        raise HashlineError('invalid_anchor', f'Invalid anchor: {anchor!r}')
    match = _ANCHOR_RE.fullmatch(anchor.strip())
    if match is None:
        raise HashlineError('invalid_anchor', f'Anchor must match LINE:hex6 format: {anchor!r}')
    lineno = int(match.group(1))
    if lineno < 1:
        raise HashlineError('invalid_anchor', f'Anchor line must be >= 1: {anchor!r}')
    return lineno, match.group(2)


def _detect_anchor_prefix_in_content(content: str) -> str | None:
    """Return the offending prefix if replacement content contains a copy-pasted hashline anchor."""
    if not isinstance(content, str) or not content:
        return None
    match = _ANCHOR_PREFIX_IN_CONTENT_RE.search(content)
    return match.group(0).strip() if match is not None else None


def _find_shifted(
    lines: list[str],
    target_line: int,
    expected_hash: str,
    *,
    radius: int = 20,
) -> tuple[str, int | None]:
    """Locate `expected_hash` at `target_line` (1-indexed) or uniquely within `±radius` lines."""
    count = len(lines)
    if count == 0:
        return 'not_found', None
    if 1 <= target_line <= count and _line_hash(lines[target_line - 1]) == expected_hash:
        return 'found', target_line
    low = max(1, target_line - max(0, radius))
    high = min(count, target_line + max(0, radius))
    matches = [lineno for lineno in range(low, high + 1) if _line_hash(lines[lineno - 1]) == expected_hash]
    if len(matches) == 1:
        return 'found', matches[0]
    if len(matches) > 1:
        return 'ambiguous', None
    return 'not_found', None


def _resolve_anchor(lines: list[str], anchor: str, *, radius: int) -> int:
    target_line, expected_hash = _parse_anchor(anchor)
    status, resolved = _find_shifted(lines, target_line, expected_hash, radius=radius)
    if status == 'found' and resolved is not None:
        return resolved - 1  # 0-indexed
    if status == 'ambiguous':
        raise HashlineError('anchor_ambiguous', f'Anchor {anchor!r} matched multiple lines within radius {radius}')
    raise HashlineError('anchor_not_found', f'Anchor {anchor!r} not found within radius {radius}')


def _resolve_with_expected(
    lines: list[str],
    expected: str,
    *,
    op: str,
    end_anchor: str | None,
) -> tuple[int, int, tuple[int, int] | None]:
    """Locate a unique fallback span using 4-pass `_seek_sequence` and `_find_with_confusables`.

    Returns `(start_idx, end_idx, inline_span)`. `inline_span` is `(col_start, col_end)`
    on the single matched line when matched as a strict inline substring.
    """
    bare = [line.rstrip('\r') for line in lines]
    pat = [line.rstrip('\r') for line in expected.split('\n')]
    if expected.endswith('\n') and pat:
        pat.pop()
    if not pat:
        raise HashlineError('anchor_not_found', 'Expected fallback text is empty')

    first = _seek_sequence(bare, pat, start=0)
    if first is not None:
        second = _seek_sequence(bare, pat, start=first + 1)
        if second is not None:
            raise HashlineError('anchor_ambiguous', 'Expected fallback text matched multiple locations')
        return first, first + len(pat) - 1, None

    if len(pat) == 1 and op == 'replace' and end_anchor is None:
        hits: list[tuple[int, int, int]] = []
        for idx, line in enumerate(bare):
            span = _find_with_confusables(line, pat[0])
            if span is not None:
                if _find_with_confusables(line[span[1]:], pat[0]) is not None:
                    raise HashlineError(
                        'anchor_ambiguous',
                        'Expected fallback text matched multiple times on the same line',
                    )
                hits.append((idx, span[0], span[1]))
                if len(hits) > 1:
                    raise HashlineError('anchor_ambiguous', 'Expected fallback text matched multiple lines')
        if len(hits) == 1:
            line_idx, col_start, col_end = hits[0]
            return line_idx, line_idx, (col_start, col_end)

    raise HashlineError('anchor_not_found', 'Neither anchor nor expected fallback text matched')


def _apply_hashline_edits(
    text: str,
    edits: list[_HashlineEdit],
    *,
    radius: int = 20,
) -> tuple[str, str]:
    """Validate and atomically apply `edits` bottom-up against `text`.

    Returns `(updated_text, fresh_anchors_excerpt)`. Raises `HashlineError`
    before modifying any lines if validation fails or spans overlap.
    Preserves each untouched line's exact ending (LF, CRLF, or embedded Unicode
    line separators) without converting mixed-ending files.
    """
    lines, had_trailing_nl = _split_lines_preserving_newline(text)
    if not edits:
        return text, ''
    orig_cr = [line.endswith('\r') for line in lines]

    resolved: list[tuple[int, int, str, list[str], tuple[int, int] | None]] = []
    for edit in edits:
        if edit.op not in _VALID_OPS:
            raise HashlineError('invalid_anchor', f'Unsupported edit op: {edit.op!r}')
        if edit.op == 'insert_after' and edit.end_anchor is not None:
            raise HashlineError('invalid_anchor', 'insert_after does not accept end_anchor')
        offending = _detect_anchor_prefix_in_content(edit.replacement)
        if offending is not None:
            raise HashlineError(
                'anchor_prefix_in_content',
                f'Replacement content contains hashline anchor prefix {offending!r}; strip prefixes before editing.',
            )
        inline_span: tuple[int, int] | None = None
        try:
            start_target, _ = _parse_anchor(edit.start_anchor)
            start_idx = _resolve_anchor(lines, edit.start_anchor, radius=radius)
            if edit.end_anchor is not None:
                end_target, _ = _parse_anchor(edit.end_anchor)
                end_idx = _resolve_anchor(lines, edit.end_anchor, radius=radius)
                if end_idx < start_idx:
                    raise HashlineError(
                        'invalid_anchor',
                        f'End anchor {edit.end_anchor!r} precedes start anchor {edit.start_anchor!r}',
                    )
                if (start_idx + 1 - start_target) != (end_idx + 1 - end_target):
                    raise HashlineError(
                        'anchor_not_found',
                        'Start and end anchors shifted by different offsets; re-read file.',
                    )
            else:
                end_idx = start_idx
        except HashlineError as exc:
            if not edit.expected or exc.code == 'invalid_anchor':
                raise
            start_idx, end_idx, inline_span = _resolve_with_expected(
                lines, edit.expected, op=edit.op, end_anchor=edit.end_anchor,
            )

        if inline_span is not None:
            col_start, col_end = inline_span
            target_bare = lines[start_idx].rstrip('\r')
            new_line_body = target_bare[:col_start] + edit.replacement + target_bare[col_end:]
            raw_rep = new_line_body.split('\n')
            new_lines = [line.rstrip('\r') for line in raw_rep]
        elif edit.op == 'delete':
            new_lines = []
        elif edit.replacement == '':
            new_lines = ['']
        else:
            raw_rep = edit.replacement.split('\n')
            if edit.replacement.endswith('\n'):
                raw_rep.pop()
            new_lines = [line.rstrip('\r') for line in raw_rep]
        resolved.append((start_idx, end_idx, edit.op, new_lines, inline_span))

    # Order-independent overlap check across all pairs of resolved edits.
    for i in range(len(resolved)):
        s1, e1, op1, _, _ = resolved[i]
        for j in range(i + 1, len(resolved)):
            s2, e2, op2, _, _ = resolved[j]
            if max(s1, s2) <= min(e1, e2):
                raise HashlineError(
                    'overlapping_edits',
                    f'Overlapping {op1}/{op2} edits touching lines {s1 + 1}-{e1 + 1} and {s2 + 1}-{e2 + 1}',
                )

    by_start = sorted(resolved, key=lambda item: (item[0], item[1]))
    last_touched = any(
        (op in ('delete', 'replace') and end_idx == len(lines) - 1)
        or (op == 'insert_after' and end_idx == len(lines) - 1)
        for _, end_idx, op, _, _ in resolved
    )
    # Apply bottom-up so earlier line indices remain valid. Preserve per-line CRLF endings.
    updated = list(lines)
    for start_idx, end_idx, op, new_lines, _ in sorted(resolved, key=lambda item: (item[0], item[1]), reverse=True):
        if op == 'insert_after':
            cr = orig_cr[end_idx]
            if (end_idx == len(orig_cr) - 1 and not had_trailing_nl
                    and not cr and end_idx > 0 and orig_cr[end_idx - 1]):
                cr = True
                if not updated[end_idx].endswith('\r'):
                    updated[end_idx] = updated[end_idx] + '\r'
            formatted = [line + '\r' if cr else line for line in new_lines]
            insert_at = end_idx + 1
            updated[insert_at:insert_at] = formatted
        elif op == 'delete':
            del updated[start_idx:end_idx + 1]
        else:
            span_cr = orig_cr[start_idx:end_idx + 1]
            formatted = [
                line + '\r' if (span_cr[idx] if idx < len(span_cr) else span_cr[-1]) else line
                for idx, line in enumerate(new_lines)
            ]
            updated[start_idx:end_idx + 1] = formatted

    # Avoid leaving a stray trailing '\r' when the last line of a CRLF file without a trailing '\n' is touched.
    if updated and not had_trailing_nl and last_touched and updated[-1].endswith('\r'):
        updated[-1] = updated[-1][:-1]

    out_text = '\n'.join(updated)
    if updated and had_trailing_nl:
        out_text += '\n'

    excerpts: list[str] = []
    if updated:
        delta = 0
        final_ranges: list[tuple[int, int]] = []
        for start_idx, end_idx, op, new_lines, _ in by_start:
            if op == 'insert_after':
                lo = end_idx + 1 + delta
                hi = lo + max(0, len(new_lines) - 1)
                delta += len(new_lines)
            elif op == 'delete':
                lo = max(0, start_idx + delta)
                hi = lo
                delta -= (end_idx - start_idx + 1)
            else:
                lo = start_idx + delta
                hi = lo + max(0, len(new_lines) - 1)
                delta += len(new_lines) - (end_idx - start_idx + 1)
            ctx_lo = max(0, lo - 2)
            ctx_hi = min(len(updated) - 1, hi + 2)
            if final_ranges and ctx_lo <= final_ranges[-1][1] + 1:
                final_ranges[-1] = (final_ranges[-1][0], max(final_ranges[-1][1], ctx_hi))
            else:
                final_ranges.append((ctx_lo, ctx_hi))
        for ctx_lo, ctx_hi in final_ranges:
            chunk = '\n'.join(
                f'{i + 1}:{_line_hash(updated[i])}→{updated[i].rstrip(chr(13))}'
                for i in range(ctx_lo, ctx_hi + 1)
            )
            excerpts.append(chunk)

    return out_text, '\n...\n'.join(excerpts)


def _split_keep_lf(text: str) -> list[str]:
    """Split on `\\n` keeping the trailing `\\n` on each chunk (preserving `\\r` and Unicode separators)."""
    if not text:
        return []
    parts = text.split('\n')
    out = [part + '\n' for part in parts[:-1]]
    if parts[-1]:
        out.append(parts[-1])
    return out


def plan_hashline_patch(
    original: str,
    raw_edits: list[dict],
    *,
    radius: int = 20,
) -> tuple[str | None, str | None, str]:
    """Validate hashline edits against `original` and return `(old_string, new_string, anchors)`.

    Returns a minimal unique `(old_string, new_string)` span suitable for passing
    directly to Hermes's `patch` tool (preserving Hermes's hook gate and write
    safety checks). Returns `(None, None, anchors)` when edits are a no-op.
    """
    edits: list[_HashlineEdit] = []
    for item in raw_edits:
        if not isinstance(item, dict) or 'start_anchor' not in item:
            raise HashlineError('invalid_anchor', f'Each edit must be a dict with start_anchor: {item!r}')
        expected_raw = item.get('expected')
        edits.append(_HashlineEdit(
            start_anchor=item['start_anchor'],
            end_anchor=item.get('end_anchor'),
            replacement=str(item.get('replacement', '')),
            op=str(item.get('op', 'replace')),
            expected=(str(expected_raw) if expected_raw is not None else None),
        ))
    updated, excerpt = _apply_hashline_edits(original, edits, radius=radius)
    if updated == original:
        return None, None, excerpt

    old_chunks = _split_keep_lf(original)
    new_chunks = _split_keep_lf(updated)
    max_pre = min(len(old_chunks), len(new_chunks))
    pre = 0
    while pre < max_pre and old_chunks[pre] == new_chunks[pre]:
        pre += 1
    max_suf = max_pre - pre
    suf = 0
    while suf < max_suf and old_chunks[len(old_chunks) - 1 - suf] == new_chunks[len(new_chunks) - 1 - suf]:
        suf += 1

    lo_old, hi_old = pre, len(old_chunks) - suf
    lo_new, hi_new = pre, len(new_chunks) - suf
    while True:
        old_span = ''.join(old_chunks[lo_old:hi_old])
        if old_span and original.count(old_span) == 1:
            return old_span, ''.join(new_chunks[lo_new:hi_new]), excerpt
        expanded = False
        if lo_old > 0 and lo_new > 0:
            lo_old -= 1
            lo_new -= 1
            expanded = True
        if hi_old < len(old_chunks) and hi_new < len(new_chunks):
            hi_old += 1
            hi_new += 1
            expanded = True
        if not expanded:
            return original, updated, excerpt


WORKSPACE_HOME = Path('/run/workspace/home')


def _read_confined_regular_file(base_dir: Path, raw_path: str, *, max_bytes: int) -> str:
    """Read a regular UTF-8 file without following symlinks.

    The file is inside `base_dir`, the shell's folder, or for a full path also inside the workspace home,
    as for an ordinary patch."""
    if not isinstance(raw_path, str) or not raw_path or '\x00' in raw_path or raw_path.startswith('~'):
        raise ValueError('Hashline path must be a regular workspace path.')
    candidate = Path(raw_path)
    if '..' in candidate.parts:
        raise ValueError('Hashline path must not contain parent traversal segments.')
    base = base_dir.resolve()
    if candidate.is_absolute():
        base = next((root for root in (base, WORKSPACE_HOME) if candidate.is_relative_to(root)), None)
        if base is None:
            raise ValueError(f'Hashline path is outside the workspace. Use a path under {WORKSPACE_HOME}.')
        rel = candidate.relative_to(base)
    else:
        rel = candidate
    parts = [part for part in rel.parts if part and part != '.']
    if not parts or '..' in parts:
        raise ValueError('Hashline path must name a file inside the active workspace directory.')

    dir_fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
            os.close(dir_fd)
            dir_fd = next_fd
        file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=dir_fd)
    finally:
        os.close(dir_fd)

    try:
        st = os.fstat(file_fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError('Hashline edits require a regular file.')
        if st.st_size > max_bytes:
            raise ValueError('File exceeds maximum size for hashline edits.')
    except BaseException:
        os.close(file_fd)
        raise

    with os.fdopen(file_fd, 'r', encoding='utf-8', newline='') as handle:
        return handle.read()


def install_hashline_patch_wrapper(registry, *, max_file_bytes: int = 8 * 1024 * 1024) -> None:
    """Wrap Hermes's registered `patch` handler so `hashline_edits` runs inside Hermes's hook gate."""
    entry = registry.get_entry('patch')
    if entry is None or getattr(entry.handler, '_dezk_hashline_wrapped', False):
        return
    orig_handler = entry.handler

    def wrapped_patch(args, **kw):
        if not (isinstance(args, dict) and 'hashline_edits' in args):
            return orig_handler(args, **kw)
        mixed = sorted(key for key in ('old_string', 'new_string', 'replace_all', 'mode') if key in args)
        if mixed:
            return canonical_json({
                'success': False,
                'error': f'Do not mix hashline_edits with {", ".join(mixed)}.',
            }).decode()
        raw_edits = args.get('hashline_edits')
        path = args.get('path')
        if not isinstance(raw_edits, list) or not raw_edits or not isinstance(path, str):
            return canonical_json({
                'success': False,
                'error': 'hashline_edits requires a non-empty list and a string path.',
            }).decode()
        from tools.terminal_tool_lifecycle import get_active_env
        env = get_active_env(kw.get('task_id'))
        base_dir = Path(getattr(env, 'cwd', None) or WORKSPACE_HOME)
        try:
            original_text = _read_confined_regular_file(base_dir, path, max_bytes=max_file_bytes)
            old_span, new_span, excerpt = plan_hashline_patch(original_text, raw_edits)
        except (HashlineError, OSError, UnicodeDecodeError, ValueError) as exc:
            return canonical_json({'success': False, 'error': str(exc)}).decode()
        if old_span is None:
            return canonical_json({'success': False, 'error': 'Hashline edits produced no changes.'}).decode()
        # Re-dispatch the converted {path, old_string, new_string} through Hermes's
        # handle_function_call with a distinct tool_call_id so pre_tool_call hooks
        # (content policy, secret scanning, overlays) inspect the actual text being written.
        import model_tools
        base_call_id = kw.get('tool_call_id') or uuid4().hex
        scope = turn_scope.current()
        session_id = kw.get('session_id') or getattr(scope, 'key', None)
        converted = {'path': path, 'old_string': old_span, 'new_string': new_span}
        result = model_tools.handle_function_call(
            'patch',
            converted,
            task_id=kw.get('task_id'),
            tool_call_id=f'{base_call_id}:hashline',
            session_id=session_id,
            enabled_tools=['patch'],
        )
        if isinstance(result, str):
            try:
                parsed = json.loads(result)
                if isinstance(parsed, dict) and parsed.get('success') is not False:
                    parsed['anchors'] = excerpt
                    return canonical_json(parsed).decode()
            except ValueError:
                pass
        return result

    wrapped_patch._dezk_hashline_wrapped = True
    registry.register(
        name=entry.name,
        toolset=entry.toolset,
        schema=entry.schema,
        handler=wrapped_patch,
        description=entry.description,
        check_fn=entry.check_fn,
        requires_env=entry.requires_env,
        is_async=entry.is_async,
        max_result_size_chars=entry.max_result_size_chars,
        emoji=entry.emoji,
        dynamic_schema_overrides=entry.dynamic_schema_overrides,
    )


def augment_hashline_tool_definitions(definitions: list[dict]) -> list[dict]:
    """Advertise opt-in `hashlines` on `read_file` and `hashline_edits` on `patch`."""
    out: list[dict] = []
    for entry in definitions:
        fn = entry.get('function') if isinstance(entry, dict) else None
        name = fn.get('name') if isinstance(fn, dict) else None
        if name == 'read_file':
            copied = copy.deepcopy(entry)
            props = copied['function'].setdefault('parameters', {}).setdefault('properties', {})
            props['hashlines'] = {
                'type': 'boolean',
                'description': 'When true, prefix each returned line with a LINE:HASH→ anchor for patch hashline_edits.',
            }
            out.append(copied)
        elif name == 'patch':
            copied = copy.deepcopy(entry)
            params = copied['function'].setdefault('parameters', {})
            props = params.setdefault('properties', {})
            props['hashline_edits'] = {
                'type': 'array',
                'description': (
                    'Optional atomic line-anchored edits using LINE:HASH anchors from read_file(hashlines=true). '
                    'Dispatched through patch so all write guards apply.'
                ),
                'items': {
                    'type': 'object',
                    'properties': {
                        'start_anchor': {'type': 'string'},
                        'end_anchor': {'type': 'string'},
                        'op': {'type': 'string', 'enum': ['replace', 'insert_after', 'delete']},
                        'replacement': {'type': 'string'},
                        'expected': {'type': 'string'},
                    },
                    'required': ['start_anchor'],
                    # The host refuses a turn whose tool table has an open nested object.
                    'additionalProperties': False,
                },
            }
            if isinstance(params.get('required'), list):
                params['required'] = [field for field in params['required'] if field not in ('old_string', 'new_string')]
            out.append(copied)
        else:
            out.append(entry)
    return out


def _normalize_confusables_with_map(text: str) -> tuple[str, list[int]]:
    """Normalize narrow typography confusables and return `(normalized, orig_index_map)`.

    `orig_index_map[i]` gives the character index in `text` corresponding to
    normalized index `i`, with sentinel `len(text)` appended at the end.
    """
    out_chars: list[str] = []
    index_map: list[int] = []
    for orig_idx, ch in enumerate(text):
        replacement = _CONFUSABLE_MAP.get(ch)
        if replacement is None:
            out_chars.append(ch)
            index_map.append(orig_idx)
        else:
            for rep_ch in replacement:
                out_chars.append(rep_ch)
                index_map.append(orig_idx)
    index_map.append(len(text))
    return ''.join(out_chars), index_map


def _find_with_confusables(haystack: str, needle: str) -> tuple[int, int] | None:
    """Find `needle` in `haystack` (exact first, then confusable-normalized).

    Returns original `(start, end)` character slice indices in `haystack`, or None.
    """
    if not needle:
        return None
    exact = haystack.find(needle)
    if exact != -1:
        return exact, exact + len(needle)
    norm_haystack, hay_map = _normalize_confusables_with_map(haystack)
    norm_needle, _ = _normalize_confusables_with_map(needle)
    search_from = 0
    while True:
        idx = norm_haystack.find(norm_needle, search_from)
        if idx == -1:
            return None
        end_norm = idx + len(norm_needle)
        starts_inside_expansion = idx > 0 and hay_map[idx] == hay_map[idx - 1]
        ends_inside_expansion = end_norm < len(hay_map) - 1 and hay_map[end_norm] == hay_map[end_norm - 1]
        if starts_inside_expansion or ends_inside_expansion:
            search_from = idx + 1
            continue
        return hay_map[idx], hay_map[end_norm]


def _seek_sequence(
    lines: list[str],
    pattern: list[str],
    *,
    start: int = 0,
    eof: bool = False,
) -> int | None:
    """Match `pattern` in `lines` using 4 passes of decreasing strictness.

    Passes: (1) exact, (2) rstrip, (3) strip, (4) strip + confusable normalize.
    When `eof=True`, tries anchoring at the end of `lines` first.
    """
    if not pattern:
        return start
    pat_len = len(pattern)
    if pat_len > len(lines) or start > len(lines) - pat_len:
        return None

    def _norm(line: str) -> str:
        return _normalize_confusables_with_map(line.strip())[0]

    transforms = (
        lambda s: s,
        lambda s: s.rstrip(),
        lambda s: s.strip(),
        _norm,
    )
    end_pos = len(lines) - pat_len
    for transform in transforms:
        norm_pat = [transform(line) for line in pattern]
        if eof and end_pos >= start:
            if [transform(line) for line in lines[end_pos:end_pos + pat_len]] == norm_pat:
                return end_pos
        for idx in range(start, end_pos + 1):
            if [transform(line) for line in lines[idx:idx + pat_len]] == norm_pat:
                return idx
    return None
