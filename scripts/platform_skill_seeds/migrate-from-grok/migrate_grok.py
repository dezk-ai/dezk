#!/usr/bin/env python3
"""Deterministic helper for the migrate-from-grok skill (stdlib only).

Subcommands:
  inspect <archive_path> --out <dir>
      Inspects a Grok Bot workspace-wide backup zip, single-bot backup zip,
      or xAI prod-grok-backend.json export. Scans and quarantines/redacts
      secrets before staging text files into --out, enforces Dezk memory
      bounds by indexing oversized memories into context/<slug>/, classifies
      routines (flagging stale enabled flags and event triggers), extracts
      external domains for network allowlist review, triages connectors,
      scans apps/artifacts for porting issues, and emits report.json.

  convert-skills <staged_dir> <dest_dir>
      Converts exported or reconstructed markdown workflow files under
      <staged_dir>/bots/*/skills/ into Hermes-compatible SKILL.md bundles
      under <dest_dir>/<skill-slug>/ (<= 64 KiB each).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import zipfile
from pathlib import Path

INSTRUCTIONS_LIMIT = 8192
MEMORY_FILE_LIMIT = 16 * 1024
USER_AUTO_READ_CHARS = 1400
MEMORY_AUTO_READ_CHARS = 2200
ROUTINE_PROMPT_LIMIT = 2000
SKILL_FILE_LIMIT = 64 * 1024
MAX_ZIP_BYTES = 100 * 1024 * 1024
MAX_ZIP_ENTRIES = 2000
MAX_ENTRY_BYTES = 8 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED_BYTES = 64 * 1024 * 1024

VALID_ICONS = frozenset((
    'briefcase', 'inbox', 'calendar', 'chart', 'handshake', 'document', 'shield',
    'megaphone', 'globe', 'wrench', 'bank', 'clock', 'users', 'scale', 'target',
    'lightbulb', 'lock', 'idcard', 'trend', 'cart', 'plane', 'book', 'table',
    'code', 'apps',
))

SECRET_PATTERNS = (
    ('aws_access_key', re.compile(r'\bAKIA[0-9A-Z]{16}\b')),
    ('sk_api_key', re.compile(r'\bsk-[A-Za-z0-9_-]{20,}\b')),
    ('xai_api_key', re.compile(r'\bxai-[A-Za-z0-9_-]{20,}\b')),
    ('github_token', re.compile(r'\bgh[pousr]_[A-Za-z0-9]{20,}\b')),
    ('gitlab_token', re.compile(r'\bglpat-[A-Za-z0-9_-]{15,}\b')),
    ('oauth_access_token', re.compile(r'\bya29\.[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])')),
    ('slack_token', re.compile(r'\bxox[baprs]-[A-Za-z0-9-]{10,}\b')),
    ('bearer_token', re.compile(r'\bBearer\s+[A-Za-z0-9._-]{20,}\b')),
    ('private_key', re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)')),
    ('meeting_passcode', re.compile(r'(?i)(passcode|access\s+code|meeting\s+pwd|pwd)\s*[:=]\s*([A-Za-z0-9_-]{4,32})')),
    ('kv_secret', re.compile(r'(?i)(api[_-]?key|client[_-]?secret|access[_-]?token|refresh[_-]?token|password|passwd)(["\']?\s*[:=]\s*)(?:"([^"\r\n]{12,})"|\'([^\'\r\n]{12,})\'|([^\s"\']{12,}))')),
    ('unsub_token_url', re.compile(r'https?://[^\s"\'<>]*(?:unsubscribe|optout|opt-out)[^\s"\'<>]*[?&][^\s"\'<>]+', re.I)),
    ('tax_id_ein', re.compile(r'\b\d{2}-\d{7}\b')),
    ('ssn', re.compile(r'\b\d{3}-\d{2}-\d{4}\b')),
)

ENV_FILE_RE = re.compile(r'(^|/)\.env(\.[^/]+)?$', re.I)
BINARY_EXTS = frozenset((
    '.pdf', '.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg', '.ico', '.bmp',
    '.mp4', '.mov', '.webm', '.mp3', '.m4a', '.wav', '.flac', '.zip', '.gz',
    '.tar', '.woff', '.woff2', '.ttf', '.bin', '.sqlite', '.db',
))
SCRATCH_PATH_RE = re.compile(r'(^|/)(\.playwright-mcp|node_modules|__pycache__|spam-clear|spam_batch|unsub-099|tmp|cache)/', re.I)

PLATFORM_SKILL_RULES = (
    (('newspaper', 'morning paper', 'news digest', 'daily brief'), 'web-research', 'chart'),
    (('stock', 'investor', 'portfolio', 'market brief', 'ticker', 'equity'), 'stock-quotes-news', 'trend'),
    (('mail cleanup', 'unsubscribe', 'spam', 'marketing mail'), 'inbox-triage', 'inbox'),
    (('inbox', 'email triage', 'mail triage', 'unread mail'), 'inbox-triage', 'inbox'),
    (('chief of staff', 'morning briefing', 'calendar'), 'agent-todo', 'briefcase'),
    (('contract', 'legal', 'lawyer', 'divorce', 'subpoena', 'compliance'), 'contract-review', 'scale'),
    (('dashboard', 'kpi', 'tracker'), 'dashboard', 'chart'),
    (('web app', 'postgres', 'sqlite', 'webapp', 'portal'), 'build-and-share-app', 'apps'),
    (('diagram', 'flowchart', 'timeline', 'org chart'), 'diagrams', 'document'),
    (('document', 'slide', 'deck', 'spreadsheet', 'report'), 'create-and-deliver-documents', 'document'),
    (('research', 'competitor'), 'web-research', 'globe'),
    (('code', 'github', 'gitlab', 'repo', 'datacenter', 'server', 'infra'), 'analyze-local-files', 'code'),
    (('sales', 'crm', 'follow-up', 'lead'), 'sales-follow-up', 'handshake'),
    (('meeting', 'agenda'), 'meeting-prep', 'calendar'),
    (('helpdesk', 'ticket', 'support'), 'helpdesk-triage', 'wrench'),
    (('prompt', 'editor', 'writer'), 'markdown-documents', 'document'),
)

URL_RE = re.compile(r'https?://([A-Za-z0-9.-]+)(?::\d+)?(?:/[^\s"\'<>)\]]*)?', re.I)
IGNORE_DOMAINS = frozenset((
    'localhost', '127.0.0.1', '0.0.0.0', 'example.com', 'example.org',
    'grok.com', 'x.ai', 'api.x.ai', 'cursor.com',
))
APP_CHECKS = (
    ('local_storage', re.compile(r'\blocalStorage\b'), 'Replace localStorage with server-side storage.'),
    ('session_storage', re.compile(r'\bsessionStorage\b'), 'Replace sessionStorage with server-side storage.'),
    ('document_cookie', re.compile(r'\bdocument\.cookie\b'), 'Remove browser cookie access; opaque origins block cookies.'),
    ('service_worker', re.compile(r'\bserviceWorker\b'), 'Remove service worker registration.'),
    ('absolute_api_path', re.compile(r'["\'`]/api/'), 'Change absolute /api/... paths to relative ./api/... paths.'),
    ('postgres_url', re.compile(r'postgres(?:ql)?://|psycopg|pg\.Pool|pg_dump', re.I), 'Port Postgres to SQLite or connect over an internal network.'),
)

EVENT_WORDS = ('slack', 'teams', 'github', 'linear', 'sentry', 'pagerduty', 'webhook', 'on email', 'when mail', 'when a ')
STALE_WORDS = ('retired', 'inactive', 'do not recreate', 'do not enable', 'deprecated', 'turned off', 'no longer active')
PAUSED_WORDS = ('paused', 'suspended', 'stopped', 'on hold', 'disabled')
TODO_LINE_RE = re.compile(r'^\s*[-*]\s+\[\s\]\s+(.+)$')


def slugify(value: str) -> str:
    slug = re.sub(r'[^a-z0-9]+', '-', value.lower()).strip('-')
    return (slug[:48] or 'item').strip('-')


def _redact_kv(match: re.Match, label: str) -> str:
    if match.group(3) is not None:
        return f'{match.group(1)}{match.group(2)}"[REDACTED: {label}]"'
    if match.group(4) is not None:
        return f"{match.group(1)}{match.group(2)}'[REDACTED: {label}]'"
    return f'{match.group(1)}{match.group(2)}[REDACTED: {label}]'


def sanitize_text(filename: str, text: str) -> tuple[str, list[dict]]:
    findings: list[dict] = []
    cleaned = text
    for label, pattern in SECRET_PATTERNS:
        matches = list(pattern.finditer(cleaned))
        if not matches:
            continue
        findings.append({'file': filename, 'kind': label, 'count': len(matches)})
        if label == 'meeting_passcode':
            cleaned = pattern.sub(lambda m, lbl=label: f'{m.group(1)}: [REDACTED: {lbl}]', cleaned)
        elif label == 'kv_secret':
            cleaned = pattern.sub(lambda m, lbl=label: _redact_kv(m, lbl), cleaned)
        else:
            cleaned = pattern.sub(f'[REDACTED: {label}]', cleaned)
    return cleaned, findings


def suggest_skills_and_icon(text: str) -> tuple[list[str], str | None]:
    low = text.lower()
    skills: list[str] = []
    icon: str | None = None
    for keywords, skill, candidate_icon in PLATFORM_SKILL_RULES:
        if any(word in low for word in keywords):
            if skill not in skills:
                skills.append(skill)
            if icon is None and candidate_icon in VALID_ICONS:
                icon = candidate_icon
    return skills, icon


def extract_domains(text: str) -> set[str]:
    domains: set[str] = set()
    for match in URL_RE.finditer(text):
        host = match.group(1).lower().rstrip('.')
        if host and host not in IGNORE_DOMAINS and '.' in host:
            domains.add(host)
    return domains


def extract_todos(text: str) -> list[str]:
    return [m.group(1).strip() for line in text.splitlines() if (m := TODO_LINE_RE.match(line))]


def split_memory(text: str, limit: int, pointer: str) -> tuple[str, bool]:
    """Return a bounded auto-read summary (<= limit chars) pointing at the full dossier."""
    stripped = text.strip()
    if not stripped:
        return '', False
    if len(stripped) <= limit:
        return stripped, False
    headings = [line.strip() for line in stripped.splitlines() if line.strip().startswith('#')]
    header = (
        f'## Migrated memory index\n\n'
        f'Full memory ({len(stripped)} chars) is stored at `{pointer}`.\n'
        f'Read that file when you need details, contacts, logs, or dates.\n'
    )
    if headings:
        index_lines = '\n'.join(f'- {h.lstrip("#").strip()}' for h in headings[:24])
        candidate = f'{header}\n### Sections\n{index_lines}\n'
    else:
        candidate = f'{header}\n### Preview\n{stripped[:max(200, limit - len(header) - 40)]}\n'
    if len(candidate) > limit:
        candidate = candidate[:limit - 1].rstrip() + '\n'
    return candidate, True


def parse_routines(text: str) -> list[dict]:
    """Parse markdown routine sections (## Heading) and flag stale/paused/retired/event triggers."""
    sections: list[tuple[str, str]] = []
    title = None
    buf: list[str] = []
    for line in text.splitlines():
        if line.startswith('## '):
            if title is not None:
                sections.append((title, '\n'.join(buf).strip()))
            title = line[3:].strip()
            buf = []
        elif title is not None:
            buf.append(line)
    if title is not None:
        sections.append((title, '\n'.join(buf).strip()))

    routines: list[dict] = []
    for name, body in sections:
        low = body.lower()
        has_stale_flag = 'enabled: true' in low or 'stale' in low
        status_match = re.search(r'(?i)\*\*(?:actual\s+)?status:\*\*\s*(.+)', body)
        status_line = status_match.group(1).strip().lower() if status_match else ''
        if any(w in status_line or w in low[:400] for w in STALE_WORDS):
            status = 'stale-enabled' if has_stale_flag else 'retired'
        elif any(w in status_line for w in PAUSED_WORDS) or 'paused this routine' in low:
            status = 'stale-enabled' if has_stale_flag else 'paused'
        elif 'unverified' in status_line or 'confirm in that bot' in low:
            status = 'unverified'
        elif 'enabled' in status_line or 'active' in status_line:
            status = 'active'
        else:
            status = 'unverified'

        cron_match = re.search(r'(?i)\*\*cron(?:\s*/\s*event\s*filter)?:\*\*\s*`?([^\n`]+)`?', body)
        tz_match = re.search(r'(?i)\*\*timezone:\*\*\s*([^\n(]+)', body)
        trig_match = re.search(r'(?i)\*\*trigger\s*type:\*\*\s*([^\n]+)', body)
        prompt_match = re.search(r'```[^\n]*\n([\s\S]*?)```', body)
        prompt = prompt_match.group(1).strip() if prompt_match else ''
        trig_text = (trig_match.group(1) if trig_match else '').lower()
        if ('schedule' in trig_text or 'cron' in trig_text or 'interval' in trig_text
                or (cron_match and not any(w in trig_text for w in EVENT_WORDS))):
            trigger = 'schedule'
        elif any(w in trig_text or w in low[:300] for w in EVENT_WORDS):
            trigger = 'event-driven'
        else:
            trigger = 'schedule' if cron_match else 'unclassified'

        prompt_bytes = len(prompt.encode('utf-8'))
        routines.append({
            'name': name,
            'status': status,
            'stale_flag': status == 'stale-enabled',
            'trigger': trigger,
            'cron': cron_match.group(1).strip() if cron_match else '',
            'timezone': tz_match.group(1).strip() if tz_match else '',
            'prompt_bytes': prompt_bytes,
            'extract_to_skill': prompt_bytes > ROUTINE_PROMPT_LIMIT or prompt.count('\n') >= 12,
            'requires_confirmation': status != 'active',
            'skip_import': status in ('retired', 'paused', 'stale-enabled'),
            'domains': sorted(extract_domains(body)),
        })
    return routines


def triage_connectors(text: str) -> dict[str, list[str]]:
    buckets: dict[str, list[str]] = {
        'mail_calendar_drive': [],
        'office_suite': [],
        'chat': [],
        'remote_mcp': [],
        'coding': [],
        'unsupported_native': [],
        'other': [],
    }
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith('|') or line.startswith('|---') or line.lower().startswith('| service'):
            continue
        cols = [c.strip() for c in line.strip('|').split('|')]
        if not cols or not cols[0]:
            continue
        label = ' — '.join(c for c in cols[:2] if c)
        low = line.lower()
        if any(k in low for k in ('mail', 'calendar', 'drive')):
            buckets['mail_calendar_drive'].append(label)
        elif any(k in low for k in ('onedrive', 'sharepoint', 'teams', 'office')):
            buckets['office_suite'].append(label)
        elif 'slack' in low:
            buckets['chat'].append(label)
        elif 'mcp' in low:
            buckets['remote_mcp'].append(label)
        elif any(k in low for k in ('github', 'gitlab', 'origin', 'cursor')):
            buckets['coding'].append(label)
        elif any(k in low for k in ('x ', 'twitter', 'finance', 'linear', 'sentry', 'pagerduty')):
            buckets['unsupported_native'].append(label)
        else:
            buckets['other'].append(label)
    return {k: v for k, v in buckets.items() if v}


def scan_app_issues(filename: str, text: str) -> list[dict]:
    issues = []
    for kind, pattern, advice in APP_CHECKS:
        if pattern.search(text):
            issues.append({'file': filename, 'kind': kind, 'advice': advice})
    return issues


def _write_staged(out_dir: Path, rel: str, text: str) -> Path:
    safe_rel = Path(rel)
    if safe_rel.is_absolute() or '..' in safe_rel.parts:
        raise ValueError(f'Unsafe relative path: {rel}')
    dest = out_dir / safe_rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text, encoding='utf-8')
    return dest


def _clear_managed_outputs(out_dir: Path) -> None:
    """Remove outputs from an earlier inspect run without following symlinks."""
    for subdir in ('raw', 'context', 'memory'):
        target = out_dir / subdir
        if target.is_symlink():
            target.unlink()
        elif target.exists() and target.is_dir():
            shutil.rmtree(target)
    for fname in ('report.json', 'account-summary.md'):
        target = out_dir / fname
        if target.is_symlink():
            target.unlink()
        elif target.exists() and target.is_file():
            target.unlink()


def _inspect_account_json(path: Path, out_dir: Path) -> dict:
    if path.stat().st_size > MAX_ZIP_BYTES:
        raise ValueError(f'Account export exceeds {MAX_ZIP_BYTES} bytes.')
    raw = path.read_text(encoding='utf-8', errors='replace')
    cleaned, findings = sanitize_text(path.name, raw)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ValueError(f'Invalid JSON in account export (after redaction): {exc.msg}') from None
    conversations = data.get('conversations') if isinstance(data, dict) else data if isinstance(data, list) else []
    count = len(conversations) if isinstance(conversations, list) else 0
    summary = (
        f'# Grok account export summary\n\n'
        f'- Conversations found: {count}\n'
        f'- Redactions applied: {len(findings)}\n'
        f'\nDo not copy raw chat transcripts into Dezk memory.\n'
        f'Extract recurring instructions, skills, and open decisions into focused notes.\n'
    )
    _clear_managed_outputs(out_dir)
    _write_staged(out_dir, 'account-summary.md', summary)
    report = {
        'format': 'account-json',
        'conversations': count,
        'quarantined_files': [],
        'redactions': findings,
        'bots': [],
        'shared_memory': None,
        'connectors': {},
        'egress_domains': [],
        'app_issues': [],
        'todos': [],
    }
    _write_staged(out_dir, 'report.json', json.dumps(report, indent=2, sort_keys=True) + '\n')
    return report


def _strip_top_prefix(names: list[str]) -> str:
    if not names or any('/' not in n for n in names):
        return ''
    first = names[0].split('/', 1)[0]
    if all(n.split('/', 1)[0] == first for n in names):
        return first + '/'
    return ''


def inspect_archive(archive_path: Path, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    if archive_path.suffix.lower() == '.json':
        return _inspect_account_json(archive_path, out_dir)
    if archive_path.stat().st_size > MAX_ZIP_BYTES:
        raise ValueError(f'Archive exceeds {MAX_ZIP_BYTES} bytes.')

    quarantined: list[str] = []
    skipped_binary: list[str] = []
    redactions: list[dict] = []
    texts: dict[str, str] = {}
    app_issues: list[dict] = []
    domains: set[str] = set()
    todos: list[dict] = []

    total_uncompressed = 0
    with zipfile.ZipFile(archive_path) as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ValueError(f'Archive has {len(infos)} entries (max {MAX_ZIP_ENTRIES}).')
        raw_names = [i.filename for i in infos]
        prefix = _strip_top_prefix(raw_names)
        for info in infos:
            rel = info.filename[len(prefix):] if prefix and info.filename.startswith(prefix) else info.filename
            if not rel or rel.startswith('/') or '..' in Path(rel).parts:
                quarantined.append(info.filename)
                continue
            if ENV_FILE_RE.search(rel):
                quarantined.append(rel)
                continue
            if SCRATCH_PATH_RE.search(rel) or Path(rel).suffix.lower() in BINARY_EXTS:
                skipped_binary.append(rel)
                continue
            if info.file_size > MAX_ENTRY_BYTES:
                raise ValueError(f'Archive entry exceeds {MAX_ENTRY_BYTES} bytes: {rel}')
            with zf.open(info) as handle:
                raw = handle.read(MAX_ENTRY_BYTES + 1)
            if len(raw) > MAX_ENTRY_BYTES:
                raise ValueError(f'Archive entry exceeds {MAX_ENTRY_BYTES} bytes: {rel}')
            total_uncompressed += len(raw)
            if total_uncompressed > MAX_TOTAL_UNCOMPRESSED_BYTES:
                raise ValueError(f'Archive uncompressed text exceeds {MAX_TOTAL_UNCOMPRESSED_BYTES} bytes.')
            try:
                content = raw.decode('utf-8')
            except UnicodeDecodeError:
                skipped_binary.append(rel)
                continue
            cleaned, hits = sanitize_text(rel, content)
            redactions.extend(hits)
            texts[rel] = cleaned
            if rel.endswith(('.py', '.js', '.ts', '.tsx', '.html', '.sql', '.json')) or rel.endswith('apps.md'):
                app_issues.extend(scan_app_issues(rel, cleaned))

    _clear_managed_outputs(out_dir)
    for rel, cleaned in texts.items():
        _write_staged(out_dir, f'raw/{rel}', cleaned)

    is_workspace = any(k.startswith('bots/') for k in texts) or any(k.startswith('shared/') for k in texts)
    fmt = 'workspace-backup' if is_workspace else 'single-bot-backup'

    bot_dirs: dict[str, dict[str, str]] = {}
    shared_memory_text = ''
    connectors_text = ''
    if is_workspace:
        shared_memory_text = texts.get('shared/memory.md', '')
        connectors_text = texts.get('shared/connectors.md', '')
        for rel, content in sorted(texts.items()):
            if rel.startswith('bots/'):
                parts = rel.split('/', 2)
                if len(parts) == 3:
                    bot_dirs.setdefault(parts[1], {})[parts[2]] = content
    else:
        single_slug = slugify(prefix.rstrip('/') or archive_path.stem)
        shared_memory_text = texts.get('shared-memory.md', '')
        connectors_text = texts.get('connectors.md', '')
        bot_dirs[single_slug] = dict(texts)

    if connectors_text:
        domains.update(extract_domains(connectors_text))

    shared_bytes = len(shared_memory_text.encode('utf-8'))
    shared_index, shared_split = split_memory(shared_memory_text, MEMORY_AUTO_READ_CHARS, '~/context/shared/memory.md')
    shared_dossier = '~/context/shared/memory.md' if shared_memory_text.strip() else None
    if shared_memory_text:
        _write_staged(out_dir, 'context/shared/memory.md', shared_memory_text)
        _write_staged(out_dir, 'memory/shared-MEMORY.md', shared_index)
        for item in extract_todos(shared_memory_text):
            todos.append({'bot': 'shared', 'text': item})

    bots_report: list[dict] = []
    for slug, files in sorted(bot_dirs.items()):
        agent_md = files.get('agent.md', '')
        memory_md = files.get('memory.md', '')
        routines_md = files.get('routines.md', '')
        readme_md = files.get('README.md', '')
        skill_files = {k: v for k, v in sorted(files.items()) if k.startswith('skills/') and k.endswith('.md')
                       and not k.endswith('/README.md')}

        title_match = re.search(r'^#\s+(.+)$', agent_md, re.M)
        name_match = re.search(r'(?i)\*\*name:\*\*\s*(.+)', agent_md)
        name = (name_match.group(1) if name_match else title_match.group(1) if title_match else slug).strip()[:80]
        instructions = agent_md.strip()
        instr_bytes = len(instructions.encode('utf-8'))
        combined_text = '\n'.join((name, agent_md, memory_md, routines_md, *skill_files.values()))
        suggested_skills, icon = suggest_skills_and_icon(combined_text)
        completeness = 'partial' if ('partial' in readme_md.lower() or 'incomplete' in readme_md.lower()
                                     or 'direct export' in readme_md.lower() or not memory_md.strip()) else 'full'

        routines = parse_routines(routines_md) if routines_md else []
        for r in routines:
            domains.update(r['domains'])
        for content in skill_files.values():
            domains.update(extract_domains(content))

        mem_bytes = len(memory_md.encode('utf-8'))
        mem_chars = len(memory_md.strip())
        dossier_rel = f'context/{slug}/memory.md'
        dossier_path = f'~/{dossier_rel}' if memory_md.strip() else None
        mem_index, mem_split = split_memory(memory_md, MEMORY_AUTO_READ_CHARS, f'~/{dossier_rel}')
        if memory_md.strip():
            _write_staged(out_dir, dossier_rel, memory_md)
            _write_staged(out_dir, f'memory/bots/{slug}/MEMORY.md', mem_index)
            for item in extract_todos(memory_md):
                todos.append({'bot': slug, 'text': item})

        bots_report.append({
            'slug': slug,
            'name': name,
            'icon': icon,
            'completeness': completeness,
            'instructions_bytes': instr_bytes,
            'over_8kib': instr_bytes > INSTRUCTIONS_LIMIT,
            'memory_bytes': mem_bytes,
            'memory_over_16kib': mem_bytes > MEMORY_FILE_LIMIT,
            'memory_indexed_to_context': mem_split,
            'memory_status': memory_status(mem_bytes, mem_chars, dossier_path),
            'dossier_path': dossier_path,
            'skills_found': sorted(skill_files),
            'suggested_platform_skills': suggested_skills,
            'routines': routines,
        })

    report = {
        'format': fmt,
        'archive_sha256': hashlib.sha256(archive_path.read_bytes()).hexdigest(),
        'quarantined_files': sorted(quarantined),
        'skipped_binary_or_scratch': len(skipped_binary),
        'redactions': redactions,
        'shared_memory': {
            'bytes': shared_bytes,
            'over_16kib': shared_bytes > MEMORY_FILE_LIMIT,
            'indexed_to_context': shared_split,
            'status': memory_status(shared_bytes, len(shared_memory_text.strip()), shared_dossier),
            'user_auto_read_limit': USER_AUTO_READ_CHARS,
            'memory_auto_read_limit': MEMORY_AUTO_READ_CHARS,
        },
        'bots': bots_report,
        'connectors': triage_connectors(connectors_text),
        'egress_domains': sorted(domains),
        'app_issues': app_issues,
        'todos': todos,
    }
    _write_staged(out_dir, 'report.json', json.dumps(report, indent=2, sort_keys=True) + '\n')
    return report


def memory_status(mem_bytes: int, mem_chars: int, dossier_path: str | None) -> str:
    if mem_bytes == 0 or mem_chars == 0:
        return 'empty'
    kib = mem_bytes / 1024.0
    if mem_bytes > MEMORY_FILE_LIMIT:
        return f'OVER 16 KiB ({kib:.1f} KiB -> {dossier_path})'
    if mem_chars > MEMORY_AUTO_READ_CHARS:
        return f'fits in 16 KiB ({kib:.1f} KiB; indexed -> {dossier_path})'
    return f'fits in auto-read ({kib:.1f} KiB)'


def format_compact_summary(report: dict, out_dir: Path) -> dict:
    redactions = report.get('redactions', [])
    by_kind: dict[str, int] = {}
    for item in redactions:
        kind = item.get('kind', 'unknown')
        by_kind[kind] = by_kind.get(kind, 0) + int(item.get('count', 1))
    bots_compact: list[dict] = []
    for bot in report.get('bots', []):
        active: list[str] = []
        unverified: list[str] = []
        skipped_stale: list[str] = []
        for r in bot.get('routines', []):
            rname = r.get('name', 'unnamed')
            if r.get('skip_import'):
                skipped_stale.append(rname)
            elif r.get('requires_confirmation'):
                unverified.append(rname)
            else:
                active.append(rname)
        bots_compact.append({
            'slug': bot['slug'],
            'name': bot['name'],
            'icon': bot.get('icon'),
            'completeness': bot.get('completeness'),
            'instructions_bytes': bot.get('instructions_bytes', 0),
            'over_8kib': bool(bot.get('over_8kib')),
            'memory_status': bot.get('memory_status', 'empty'),
            'skills_count': len(bot.get('skills_found', [])),
            'suggested_platform_skills': bot.get('suggested_platform_skills', []),
            'routines_summary': {
                'active': active,
                'unverified': unverified,
                'skipped_stale': skipped_stale,
            },
        })
    shared = report.get('shared_memory')
    connector_buckets = {k: len(v) for k, v in sorted(report.get('connectors', {}).items())}
    summary = {
        'format': report.get('format'),
        'report_path': str(out_dir / 'report.json'),
        'quarantined_files': report.get('quarantined_files', []),
        'skipped_binary_or_scratch': report.get('skipped_binary_or_scratch', 0),
        'redaction_files': len({item['file'] for item in redactions if 'file' in item}),
        'redaction_total_matches': sum(by_kind.values()),
        'redactions_by_kind': dict(sorted(by_kind.items())),
        'shared_memory': {'bytes': shared['bytes'], 'status': shared.get('status', 'empty')} if shared else None,
        'bots': bots_compact,
        'egress_domains': report.get('egress_domains', []),
        'connector_buckets': connector_buckets,
        'app_issues_count': len(report.get('app_issues', [])),
        'todos_count': len(report.get('todos', [])),
    }
    if 'conversations' in report:
        summary['conversations'] = report['conversations']
    return summary


def install_context(staged_dir: Path, context_dir: Path, *, overwrite: bool = False) -> dict:
    src_root = (staged_dir / 'context').resolve()
    dest_root = context_dir.expanduser().resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    installed: list[dict] = []
    skipped_existing: list[str] = []
    skipped_unsafe: list[str] = []
    if src_root.is_dir():
        for src in sorted(src_root.rglob('memory.md')):
            if src.is_symlink():
                skipped_unsafe.append(str(src.relative_to(src_root)))
                continue
            resolved_src = src.resolve()
            try:
                rel = resolved_src.relative_to(src_root)
            except ValueError:
                skipped_unsafe.append(str(src.relative_to(src_root)))
                continue
            if rel.is_absolute() or '..' in rel.parts or len(rel.parts) != 2:
                skipped_unsafe.append(str(rel))
                continue
            dest = (dest_root / rel).resolve()
            try:
                dest.relative_to(dest_root)
            except ValueError:
                skipped_unsafe.append(str(rel))
                continue
            if dest.exists() and not overwrite:
                skipped_existing.append(rel.parts[0])
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            text = resolved_src.read_text(encoding='utf-8')
            dest.write_text(text, encoding='utf-8')
            raw_bytes = len(text.encode('utf-8'))
            installed.append({
                'slug': rel.parts[0],
                'path': str(dest),
                'bytes': raw_bytes,
                'over_16kib': raw_bytes > MEMORY_FILE_LIMIT,
            })

    mem_root = (staged_dir / 'memory').resolve()
    shared_index = None
    shared_file = mem_root / 'shared-MEMORY.md'
    if shared_file.is_file() and not shared_file.is_symlink():
        stext = shared_file.read_text(encoding='utf-8')
        sbytes = len(stext.encode('utf-8'))
        shared_index = {
            'path': str(shared_file),
            'chars': len(stext),
            'bytes': sbytes,
            'over_16kib': sbytes > MEMORY_FILE_LIMIT,
        }
    bot_indexes: list[dict] = []
    bots_mem_root = mem_root / 'bots'
    if bots_mem_root.is_dir():
        for idx_file in sorted(bots_mem_root.rglob('MEMORY.md')):
            if idx_file.is_symlink():
                continue
            resolved_idx = idx_file.resolve()
            try:
                rel = resolved_idx.relative_to(bots_mem_root)
            except ValueError:
                continue
            if len(rel.parts) != 2 or '..' in rel.parts:
                continue
            btext = resolved_idx.read_text(encoding='utf-8')
            bbytes = len(btext.encode('utf-8'))
            bot_indexes.append({
                'slug': rel.parts[0],
                'path': str(resolved_idx),
                'chars': len(btext),
                'bytes': bbytes,
                'over_16kib': bbytes > MEMORY_FILE_LIMIT,
            })
    return {
        'context_dir': str(dest_root),
        'installed_dossiers': installed,
        'skipped_existing': skipped_existing,
        'skipped_unsafe': skipped_unsafe,
        'shared_memory_index': shared_index,
        'bot_memory_indexes': bot_indexes,
    }


def convert_skills(staged_dir: Path, dest_dir: Path) -> list[dict]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict] = []
    raw_root = staged_dir / 'raw'
    if not raw_root.is_dir():
        return results
    used_names: set[str] = set()
    for md in sorted(raw_root.rglob('*.md')):
        if 'skills' not in md.parts or md.name.lower() == 'readme.md':
            continue
        body = md.read_text(encoding='utf-8')
        rel = md.relative_to(raw_root)
        base_name = slugify(md.stem)
        skill_name = base_name
        if skill_name in used_names:
            prefix = slugify(rel.parts[1]) if len(rel.parts) >= 3 and rel.parts[0] == 'bots' else ''
            candidate = slugify(f'{prefix}-{base_name}') if prefix else base_name
            n = 2
            while candidate in used_names:
                suffix = f'-{n}'
                stem = base_name[:max(1, 48 - len(suffix))].rstrip('-') or 'item'
                candidate = f'{stem}{suffix}'
                n += 1
            skill_name = candidate
        used_names.add(skill_name)
        title_match = re.search(r'^#\s+(.+)$', body, re.M)
        title = title_match.group(1).strip() if title_match else skill_name.replace('-', ' ').title()
        desc = f'Migrated workflow for {title}.'
        uses_curl = bool(re.search(r'\b(?:curl|wget)\b', body, re.I))
        note = ('> Note: Dezk computers do not include `curl` or `wget`; use `web_search` for public '
                'web information or Python (`urllib.request`) for allowlisted HTTP endpoints.\n\n')
        if body.lstrip().startswith('---\n'):
            skill_text = body
            if uses_curl and 'do not include `curl`' not in skill_text:
                end_front = re.match(r'^---\n.*?\n---\n\s*', skill_text, re.S)
                if end_front:
                    skill_text = skill_text[:end_front.end()] + note + skill_text[end_front.end():]
                else:
                    skill_text = note + skill_text
        else:
            front = (
                f'---\n'
                f'name: {skill_name}\n'
                f'description: "{desc.replace(chr(34), "")}"\n'
                f'version: 1.0.0\n'
                f'metadata:\n'
                f'  dezk:\n'
                f'    keywords: [{skill_name.replace("-", " ")}]\n'
                f'---\n\n'
            )
            skill_text = front + (note if uses_curl else '') + body
        size = len(skill_text.encode('utf-8'))
        target = dest_dir / skill_name / 'SKILL.md'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(skill_text, encoding='utf-8')
        results.append({'name': skill_name, 'source': str(rel), 'path': str(target),
                        'bytes': size, 'over_64kib': size > SKILL_FILE_LIMIT, 'uses_curl': uses_curl})
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Grok Bot to Dezk migration helper')
    sub = parser.add_subparsers(dest='cmd', required=True)
    p_ins = sub.add_parser('inspect', help='Inspect and sanitize a Grok Bot export archive')
    p_ins.add_argument('archive', type=Path)
    p_ins.add_argument('--out', type=Path, required=True)
    p_ins.add_argument('--full', action='store_true', help='Print the full report instead of the compact summary')
    p_sk = sub.add_parser('convert-skills', help='Wrap exported skill markdown into SKILL.md folders')
    p_sk.add_argument('staged', type=Path)
    p_sk.add_argument('dest', type=Path)
    p_ctx = sub.add_parser('install-context', help='Copy staged memory dossiers into ~/context/<slug>/memory.md')
    p_ctx.add_argument('staged', type=Path)
    p_ctx.add_argument('dest', type=Path)
    p_ctx.add_argument('--overwrite', action='store_true', help='Replace existing memory.md dossiers in dest')
    args = parser.parse_args(argv)
    if args.cmd == 'inspect':
        report = inspect_archive(args.archive, args.out)
        if args.full:
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            summary = format_compact_summary(report, args.out)
            lines = ['{']
            keys = sorted(summary)
            for idx, key in enumerate(keys):
                comma = ',' if idx + 1 < len(keys) else ''
                val = summary[key]
                if key == 'bots' and isinstance(val, list) and val:
                    lines.append('  "bots": [')
                    for b_idx, bot in enumerate(val):
                        b_comma = ',' if b_idx + 1 < len(val) else ''
                        lines.append(f'    {json.dumps(bot, sort_keys=True)}{b_comma}')
                    lines.append(f'  ]{comma}')
                else:
                    lines.append(f'  {json.dumps(key)}: {json.dumps(val, sort_keys=True)}{comma}')
            lines.append('}')
            print('\n'.join(lines))
    elif args.cmd == 'convert-skills':
        print(json.dumps(convert_skills(args.staged, args.dest), indent=2, sort_keys=True))
    elif args.cmd == 'install-context':
        print(json.dumps(install_context(args.staged, args.dest, overwrite=args.overwrite), indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
