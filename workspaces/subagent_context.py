"""Subagent forked context normalization and tool capability attenuation.

Wraps parent conversation history in `<background_context>`, keeping the last
`MAX_VERBATIM_TURNS` logical turns verbatim (with host/noise tags stripped and
large tool outputs stubbed) and summarizing older turns as single-line metadata.
Also provides `intersect_tool_capabilities` so delegated children can never
escalate permissions beyond their parent.
"""
from collections.abc import Iterable
import re

MAX_VERBATIM_TURNS = 3
DEFAULT_MAX_CONTEXT_BYTES = 16 * 1024
_TOOL_RESULT_STUB_CHARS = 500

NOISE_TAGS = (
    'platform_runtime',
    'member_steering',
    'main_agent_steering',
    'system-reminder',
    'git_status',
    'project_layout',
    'user_info',
)

_NOISE_PATTERNS = tuple(
    re.compile(rf'<{re.escape(tag)}\b[^>]*>[\s\S]*?</{re.escape(tag)}>', re.IGNORECASE)
    for tag in NOISE_TAGS
)
_BLANK_LINES_RE = re.compile(r'\n{3,}')


_WRAPPER_OPEN = '<background_context>\n'
_WRAPPER_CLOSE = '\n</background_context>'
_ESCAPE_TAG_RE = re.compile(r'<(/?background_context\b)', re.IGNORECASE)


def _escape_wrapper_tags(text: str) -> str:
    return _ESCAPE_TAG_RE.sub(r'&lt;\1', text)


def _strip_noise_tags(text: str) -> str:
    """Remove host/runtime XML noise blocks and collapse excessive blank lines."""
    if not isinstance(text, str) or not text:
        return ''
    cleaned = text
    for pattern in _NOISE_PATTERNS:
        cleaned = pattern.sub('', cleaned)
    cleaned = _BLANK_LINES_RE.sub('\n\n', cleaned)
    return cleaned.strip()


def _excerpt(text: str, *, limit: int = 100) -> str:
    compact = ' '.join(_escape_wrapper_tags(_strip_noise_tags(text)).split())
    if len(compact) > limit:
        return compact[:limit - 3] + '...'
    return compact


def _group_turns(messages: list[dict]) -> list[list[dict]]:
    turns: list[list[dict]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get('role')
        if role not in ('user', 'assistant', 'tool'):
            continue
        if role == 'user' or not turns:
            turns.append([message])
        else:
            turns[-1].append(message)
    return turns


def _summarize_turn(turn_index: int, turn: list[dict]) -> str:
    user_text = ''
    assistant_text = ''
    tool_names: list[str] = []
    for message in turn:
        role = message.get('role')
        if role == 'user' and not user_text:
            user_text = _excerpt(str(message.get('content') or ''))
        elif role == 'assistant':
            content = str(message.get('content') or '')
            if content.strip():
                assistant_text = _excerpt(content)
            for tc in message.get('tool_calls') or ():
                if isinstance(tc, dict):
                    fn = tc.get('function') if isinstance(tc.get('function'), dict) else {}
                    name = fn.get('name') or tc.get('name')
                    if isinstance(name, str) and name:
                        safe_name = _escape_wrapper_tags(name)
                        if safe_name not in tool_names:
                            tool_names.append(safe_name)
        elif role == 'tool':
            name = message.get('name')
            if isinstance(name, str) and name:
                safe_name = _escape_wrapper_tags(name)
                if safe_name not in tool_names:
                    tool_names.append(safe_name)
    tools_label = f"[{', '.join(tool_names)}]" if tool_names else '[]'
    return f'Turn {turn_index}: user="{user_text}" | tools={tools_label} | assistant="{assistant_text}"'


def _render_verbatim_turn(turn_index: int, turn: list[dict]) -> str:
    lines = [f'### Turn {turn_index}']
    for message in turn:
        role = message.get('role')
        if role == 'user':
            text = _escape_wrapper_tags(_strip_noise_tags(str(message.get('content') or '')))
            if text:
                lines.append(f'USER: {text}')
        elif role == 'assistant':
            text = _escape_wrapper_tags(_strip_noise_tags(str(message.get('content') or '')))
            if text:
                lines.append(f'ASSISTANT: {text}')
            for tc in message.get('tool_calls') or ():
                if isinstance(tc, dict):
                    fn = tc.get('function') if isinstance(tc.get('function'), dict) else {}
                    name = _escape_wrapper_tags(str(fn.get('name') or tc.get('name') or 'tool'))
                    lines.append(f'TOOL_CALL: {name}')
        elif role == 'tool':
            name = _escape_wrapper_tags(str(message.get('name') or 'tool'))
            raw = _escape_wrapper_tags(_strip_noise_tags(str(message.get('content') or '')))
            if len(raw) > _TOOL_RESULT_STUB_CHARS:
                raw = f'[tool output truncated: {name}, {len(raw)} chars]'
            lines.append(f'TOOL_RESULT ({name}): {raw}')
    return '\n'.join(lines)


def normalize_forked_context(
    messages: list[dict],
    *,
    max_verbatim_turns: int = MAX_VERBATIM_TURNS,
    max_bytes: int = DEFAULT_MAX_CONTEXT_BYTES,
) -> str:
    """Format parent `messages` into a bounded `<background_context>` block."""
    turns = _group_turns(messages)
    overhead = len((_WRAPPER_OPEN + _WRAPPER_CLOSE).encode('utf-8'))
    if not turns or max_bytes < overhead:
        return ''
    split = max(0, len(turns) - max(0, max_verbatim_turns))
    older_turns = turns[:split]
    recent_turns = turns[split:]

    older_lines = [_summarize_turn(idx + 1, turn) for idx, turn in enumerate(older_turns)]
    recent_blocks = [_render_verbatim_turn(split + idx + 1, turn) for idx, turn in enumerate(recent_turns)]

    def _assemble(o_lines: list[str], r_blocks: list[str]) -> str:
        sections = []
        if o_lines:
            sections.append('Earlier turns (summary):\n' + '\n'.join(o_lines))
        if r_blocks:
            sections.append('Recent turns:\n' + '\n\n'.join(r_blocks))
        body = '\n\n'.join(sections)
        return f'<background_context>\n{body}\n</background_context>'

    rendered = _assemble(older_lines, recent_blocks)
    # Trim oldest summary lines, then oldest verbatim turns, to stay strictly inside max_bytes.
    while len(rendered.encode('utf-8')) > max_bytes and older_lines:
        older_lines.pop(0)
        rendered = _assemble(older_lines, recent_blocks)
    while len(rendered.encode('utf-8')) > max_bytes and len(recent_blocks) > 1:
        recent_blocks.pop(0)
        rendered = _assemble(older_lines, recent_blocks)
    if len(rendered.encode('utf-8')) > max_bytes:
        marker = '[truncated]\n'
        inner_bytes = rendered[len(_WRAPPER_OPEN):-len(_WRAPPER_CLOSE)].encode('utf-8')
        avail = max(0, max_bytes - overhead)
        marker_bytes = marker.encode('utf-8')
        if avail > len(marker_bytes):
            tail = inner_bytes[-(avail - len(marker_bytes)):].decode('utf-8', errors='ignore')
            rendered = _WRAPPER_OPEN + marker + tail + _WRAPPER_CLOSE
        else:
            tail = inner_bytes[-avail:].decode('utf-8', errors='ignore') if avail > 0 else ''
            rendered = _WRAPPER_OPEN + tail + _WRAPPER_CLOSE
    return rendered


def intersect_tool_capabilities(
    parent_tools: Iterable[str],
    requested_tools: Iterable[str] | None,
    *,
    blocked_tools: Iterable[str] = (),
) -> frozenset[str]:
    """Attenuate child tools so a subagent can never exceed its parent's capabilities."""
    parent_set = set(parent_tools)
    effective = parent_set if requested_tools is None else (parent_set & set(requested_tools))
    effective -= set(blocked_tools)
    return frozenset(effective)
