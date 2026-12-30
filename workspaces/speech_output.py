"""Provider speech output for "Listen" and "Auto-read replies" (ADR 0305 slice 2).

The chat edge reads one agent reply of the member's own conversation, makes its speech text with the rules of the
browser read-aloud (:func:`speech_text`, after the Hermes desktop app's ``sanitizeTextForSpeech``) and cuts it into
parts (:func:`speech_parts`). The web application sends one part with the company's chosen endpoint to the
model-selection registry (``ModelSelectionRegistry``, action ``speak``). The registry resolves the company key with
the reason ``speech.speak`` and calls :func:`speak`, which sends one ``POST /v1/audio/speech`` with the deadline of
dictation and answers MP3 audio or a fixed failure class.
The key exists in this process only for the request header. The text and the audio exist only in memory, and
nothing here writes them to a file or a log.
This module is an application guard; the key store and its peer-credential check are the boundary.
"""
import base64
import binascii
import json
import math
import os
import re
from urllib.parse import quote

from .errors import ProviderDenied
from .speech_transcription import (DEADLINE_SECONDS, DEEPGRAM_API_BASE, ELEVENLABS_API_BASE, FAILURES,
                                   endpoint_checked, exchange, failure, speech_dialect)

# One part of a reply's speech text. A short part starts the audio soon; the browser asks for the next part while
# this one plays. OpenAI accepts at most 4096 characters, and a part stays far below that.
PART_CHARS = 400
# Streaming read-aloud: start Part 0 quickly on the first short sentence or clause, then batch later parts.
STREAM_PART_CHARS = 240
STREAM_MIN_WORDS = 8
STREAM_MIN_CHARS = 40
STREAM_FIRST_PART_CHARS = 120
STREAM_FIRST_MIN_WORDS = 3
STREAM_FIRST_MIN_CHARS = 15
STREAM_FIRST_CLAUSE_WORDS = 6
STREAM_FIRST_CLAUSE_CHARS = 32
# The audio of one part: about 30 seconds of speech is less than 1 MiB of MP3; a larger answer is not that audio.
MAX_AUDIO_BYTES = 2 * 1024 * 1024
# The parts of one reply that the edge serves; a reply of 128 KiB is at most about 330 parts.
MAX_PARTS = 512
# The allowance counts estimated spoken seconds before the call: about 15 characters a second (150 words a minute).
CHARS_PER_SECOND = 15
SUFFIX = 'audio/speech'
AUDIO_TYPE = 'audio/mpeg'
DEZK_MANAGED_AI_BASE = 'https://models.dezk.ai'
REQUEST_FIELDS = {'action', 'tenant', 'endpoint', 'text', 'voice'}
# Suggestions only; the administrator names the model and the voice that the endpoint serves.
SUGGESTED_MODELS = {'openai-api': 'gpt-4o-mini-tts', 'openai': 'tts-1'}
SUGGESTED_VOICE = 'alloy'
# OpenAI built-in TTS voices: tts-1 / tts-1-hd support 9 voices; gpt-4o-mini-tts supports all 13.
OPENAI_LEGACY_VOICES = ('alloy', 'ash', 'coral', 'echo', 'fable', 'nova', 'onyx', 'sage', 'shimmer')
OPENAI_MINI_TTS_VOICES = ('alloy', 'ash', 'ballad', 'cedar', 'coral', 'echo', 'fable',
                          'marin', 'nova', 'onyx', 'sage', 'shimmer', 'verse')
ELEVENLABS_VOICES = (
    ('EXAVITQu4vr4xnSDxMaL', 'Sarah'),
    ('21m00Tcm4TlvDq8ikWAM', 'Rachel'),
    ('Xb7hH8MSUJpSbSDYk0k2', 'Alice'),
    ('JBFqnCBsd6RMkjVDRZzb', 'George'),
    ('TX3LPaxmHKxFdv7VOQHJ', 'Liam'),
    ('nPczCjzI2devNBz1zQrb', 'Brian'),
    ('pNInz6obpgDQGcFmaJgB', 'Adam'),
    ('ErXwobaYiN019PkySvjV', 'Antoni'),
)
DEEPGRAM_AURA2_VOICES = (
    ('aura-2-thalia-en', 'Thalia'),
    ('aura-2-apollo-en', 'Apollo'),
    ('aura-2-andromeda-en', 'Andromeda'),
    ('aura-2-arcas-en', 'Arcas'),
    ('aura-2-aries-en', 'Aries'),
    ('aura-2-asteria-en', 'Asteria'),
    ('aura-2-athena-en', 'Athena'),
    ('aura-2-draco-en', 'Draco'),
    ('aura-2-helena-en', 'Helena'),
    ('aura-2-hyperion-en', 'Hyperion'),
    ('aura-2-luna-en', 'Luna'),
    ('aura-2-orion-en', 'Orion'),
    ('aura-2-zeus-en', 'Zeus'),
)
DEEPGRAM_AURA1_VOICES = (
    ('aura-asteria-en', 'Asteria'),
    ('aura-luna-en', 'Luna'),
    ('aura-stella-en', 'Stella'),
    ('aura-athena-en', 'Athena'),
    ('aura-hera-en', 'Hera'),
    ('aura-orion-en', 'Orion'),
    ('aura-arcas-en', 'Arcas'),
    ('aura-perseus-en', 'Perseus'),
    ('aura-angus-en', 'Angus'),
    ('aura-orpheus-en', 'Orpheus'),
    ('aura-helios-en', 'Helios'),
    ('aura-zeus-en', 'Zeus'),
)
_VOICE_LABELS = dict((*ELEVENLABS_VOICES, *DEEPGRAM_AURA2_VOICES, *DEEPGRAM_AURA1_VOICES))
VOICE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z')


def _with_default(base, default_voice):
    choices = list(base)
    if default_voice and default_voice not in choices:
        choices.append(default_voice)
    return choices


def _is_dezk_managed_ai_base(base_url):
    clean = (base_url or '').strip().rstrip('/').lower()
    if clean.endswith('/v1'):
        clean = clean[:-3]
    if not clean:
        return False
    override = os.environ.get('DEZK_MANAGED_AI_GATEWAY_URL', '').strip().rstrip('/').lower()
    if override.endswith('/v1'):
        override = override[:-3]
    return clean in {b for b in (DEZK_MANAGED_AI_BASE, override) if b}


def voice_choices_for(provider, model, default_voice='', *, base_url=''):
    """Voices a member may choose for a company's configured provider, URL, and model.

    Named endpoints (OpenAI, Dezk Managed AI, ElevenLabs, Deepgram) expose the model's curated built-in voices
    (plus the admin's default voice if custom); generic self-hosted OpenAI-compatible endpoints expose only the
    admin's default voice."""
    if provider == 'openai-api' or (provider == 'openai' and _is_dezk_managed_ai_base(base_url)):
        model_name = (model or '').strip().lower()
        base = OPENAI_LEGACY_VOICES if model_name in ('tts-1', 'tts-1-hd') else OPENAI_MINI_TTS_VOICES
        return _with_default(base, default_voice)
    if base_url == ELEVENLABS_API_BASE:
        return _with_default((vid for vid, _ in ELEVENLABS_VOICES), default_voice)
    if base_url == DEEPGRAM_API_BASE:
        table = DEEPGRAM_AURA1_VOICES if (model or '').strip().lower() == 'aura-1' else DEEPGRAM_AURA2_VOICES
        return _with_default((vid for vid, _ in table), default_voice)
    return [default_voice] if default_voice else []


def voice_label(voice):
    """Human-readable display name for a provider voice ID, or ``''`` for an opaque custom ID."""
    clean = voice_checked(voice)
    if clean in _VOICE_LABELS:
        return _VOICE_LABELS[clean]
    deepgram = re.fullmatch(r'aura-(?:2-)?([a-z]+)-[a-z]{2}', clean)
    if deepgram:
        name = deepgram.group(1)
        return name[0].upper() + name[1:]
    if len(clean) >= 16 and re.fullmatch(r'[A-Za-z0-9]+', clean) and any(c.isdigit() for c in clean):
        return ''
    return clean[0].upper() + clean[1:]

_FENCE_OPEN = re.compile(r'^(\s*)(`{3,}|~{3,})([^`]*)$')
_FENCE_CLOSE = re.compile(r'^\s*(`{3,}|~{3,})\s*$')
# The emoji that the browser rule removes with \p{Extended_Pictographic}, and the joiners and variation selector.
_EMOJI = re.compile('[©®‼⁉™ℹ↔-↪⌚-⏿Ⓜ▪-➿⤴⤵'
                    '⬅-⭕〰〽㊗㊙️‍⃣\U0001f000-\U0001faff]')


def _without_code(markdown):
    """The text without its fenced code blocks, by the rules of the chat's renderer (``markdown.js``)."""
    kept, fence = [], None
    for line in markdown.split('\n'):
        if fence is not None:
            close = _FENCE_CLOSE.match(line)
            if close and close.group(1)[0] == fence[0] and len(close.group(1)) >= len(fence):
                fence = None
            continue
        opened = _FENCE_OPEN.match(line)
        if opened:
            fence = opened.group(2)
            kept.append('')
            continue
        kept.append(line)
    return '\n'.join(kept)


def _table(match):
    head = [cell.strip() for cell in match.group(0).split('\n')[0].split('|') if cell.strip()]
    return '\n' + ', '.join(head) + '.\n'


def _inline_code(match):
    code = match.group(1)
    return ' ' if re.search(r'[/\\._:=()<>{}\[\]]|\d{3,}', code) else code


_SILENT_IGNORE_RE = re.compile(r'^\s*(?:\[\s*(?:no_response|ignore)\s*\]|`?no_response`?)[.!]*\s*\Z', re.IGNORECASE)


def is_silent_ignore_reply(markdown):
    """Whether a reply is the model's silent-ignore sentinel for non-directed background chatter."""
    return bool(markdown and _SILENT_IGNORE_RE.match(markdown))


def _speech_text_with_trailing_space(markdown):
    """Speech text of ``markdown`` plus whether whitespace followed the final spoken character before trimming."""
    if is_silent_ignore_reply(markdown):
        return '', False
    a, m = re.ASCII, re.MULTILINE
    text = _without_code(markdown)
    text = re.sub(r'^\|.*\|[ \t]*$(?:\n\|.*\|[ \t]*$)*', _table, text, flags=m)
    text = re.sub(r'!\[[^\]]*\]\([^)]*\)', ' ', text)
    text = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', text)
    text = re.sub(r'`([^`\n]+)`', _inline_code, text)
    text = re.sub(r'\b(?:https?|ftp|file)://\S+|\bwww\.\S+', ' ', text, flags=a | re.IGNORECASE)
    text = re.sub(
        r'\b(?:(?:[a-z0-9-]+\.)+(?:com|org|net|io|ai|dev|app|gov|edu|co|digital|cloud|xyz|me|gg|tv|info|biz|us|uk|ca|de|fr|au|jp)|[a-z0-9-]+(?:\.[a-z0-9-]+){2,})(?::\d+)?/(?:[^\s.,!?;:)\]]|[.,!?;:](?=\S))*',
        ' ', text, flags=a | re.IGNORECASE)
    text = re.sub(r'(?:^|\s)(?:~|\.{1,2})?/[\w.-]+(?:/[\w.-]+)+', ' ', text, flags=a)
    text = re.sub(r'\b[\w-]+(?:/[\w.-]+)+\.\w{1,5}\b', ' ', text, flags=a)
    text = re.sub(r'\barn:aws[a-z-]*:[^\s.,;)]+', ' ', text, flags=a | re.IGNORECASE)
    text = re.sub(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', ' ', text,
                  flags=a | re.IGNORECASE)
    text = re.sub(r'\b(?:sha(?:1|256|384|512)|md5):[0-9a-f]{6,}\b', ' ', text, flags=a | re.IGNORECASE)
    text = re.sub(r'\b0x[0-9a-f]{4,}\b', ' ', text, flags=a | re.IGNORECASE)
    text = re.sub(r'\b[a-z]{1,6}-(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{8,}\b', ' ', text,
                  flags=a | re.IGNORECASE)
    text = re.sub(r'\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,}\b', ' ', text, flags=a | re.IGNORECASE)
    text = re.sub(r'\b(?=[a-z0-9_]*[a-z])(?=[a-z0-9_]*\d)[a-z0-9_]{16,}\b', ' ', text, flags=a | re.IGNORECASE)
    text = re.sub(r'\b\d{9,}\b', ' ', text, flags=a)
    text = _EMOJI.sub(' ', text)
    text = re.sub(r'<[^>\n]+>', ' ', text)
    text = re.sub(r':[ \t]*$', '.', text, flags=m)
    text = re.sub(r'^[ \t]*(\d+)[.)][ \t]+', r'\1, ', text, flags=m | a)
    text = re.sub(r'^[ \t]*(?:[-*+]|>+|#{1,6})[ \t]+', '', text, flags=m)
    text = re.sub(r'^[ \t]*(?:-{3,}|\*{3,}|_{3,})[ \t]*$', '', text, flags=m)
    text = re.sub(r'(\*\*|__|\*|_|~~)(?=\S)([^\n]*?\S)\1', r'\2', text)
    # Explicit sentence-ending punctuation followed by whitespace (or stripped tokens like hashes/URLs/emoji),
    # checked before trimming line-end spaces and before bare '\n' synthesizes a period that '\n\n' would remove.
    trailing_space = bool(re.search(r'[.!?]["\')\]\u201d\u2019]*\s+\Z', text))
    text = re.sub(r'[ \t]+$', '', text, flags=m)
    text = re.sub(r'([^.!?,;:\n])\n', r'\1.\n', text)
    text = re.sub(r'\s+', ' ', text)
    text = re.sub(r'\s+([.,!?;])', r'\1', text)
    text = re.sub(r'([.!?])(?:\s*[.,])+', r'\1', text)
    text = re.sub(r'^[\s.,;]+', '', text)
    return text.strip(), trailing_space


def speech_text(markdown):
    """The speech text of a reply's markdown: the rules of ``speechText`` in the chat page (``read-aloud.tsx``).
    Code blocks, URLs, file paths, identifiers, hashes and emoji are silent; a link reads as its text; a table reads
    as its header cells; a colon at the end of a line becomes a stop."""
    return _speech_text_with_trailing_space(markdown)[0]


def speech_parts(text, size=PART_CHARS):
    """The text in sentence parts of at most ``size`` characters; a longer sentence is cut at a space
    (``speechParts`` of the chat page)."""
    parts, current = [], ''

    def push(value):
        if value.strip():
            parts.append(value.strip())
    for sentence in re.findall(r'[^.!?]+(?:[.!?]+|$)\s*', text):
        if current and len(current + sentence) > size:
            push(current)
            current = ''
        while len(sentence) > size:
            cut = sentence.rfind(' ', 0, size + 1)
            push(current + sentence[:cut if cut > 0 else size])
            current = ''
            sentence = sentence[cut + 1 if cut > 0 else size:]
        current += sentence
    push(current)
    return parts


def stable_streaming_markdown(markdown):
    """Prefix of in-flight ``markdown`` with no unclosed Markdown constructs that later tokens could remove.

    Mirrors ``stableStreamingMarkdown`` in ``frontend/src/read-aloud.tsx`` and runs in O(N) linear time.
    Holds back unclosed fenced code blocks, partial fence openers, incomplete trailing table lines, unclosed
    links/images (``[...](...)`` / ``![...](...)``), and unclosed single-line code/HTML/emphasis spans on the last line.
    """
    if not markdown:
        return ''
    text = _without_code(markdown)
    n = len(text)
    # Linear scan across the whole prefix for unclosed link/image constructs (which may span newlines),
    # skipping closed single-line inline code spans so an unmatched '[' inside `...` does not stall streaming.
    spans = []
    i = 0
    while i < n:
        ch = text[i]
        if ch == '`':
            nl = text.find('\n', i + 1)
            close = text.find('`', i + 1, nl if nl != -1 else n)
            if close != -1:
                i = close + 1
                continue
        if ch == '[' or (ch == '!' and i + 1 < n and text[i + 1] == '['):
            open_end = i + 2 if ch == '!' else i + 1
            close = text.find(']', open_end)
            if close == -1 or close + 1 >= n:
                text = text[:i]
                break
            if text[close + 1] == '(':
                end = text.find(')', close + 2)
                if end == -1:
                    text = text[:i]
                    break
                spans.append((i, end))
                i = end + 1
                continue
            i = close + 1
            continue
        i += 1
    # On the final (unterminated) line, hold back partial fence openers, table lines, and unclosed inline spans,
    # skipping already-closed link/image constructs so characters inside their alt text or URL never slice them.
    line_start = text.rfind('\n') + 1
    s = 0
    while s < len(spans) and spans[s][1] < line_start:
        s += 1
    inside_multiline = s < len(spans) and spans[s][0] < line_start
    if not inside_multiline:
        stripped_last = text[line_start:].lstrip(' \t')
        if (stripped_last.startswith('|')
                or (stripped_last and set(stripped_last) <= {'`', '~'} and len(stripped_last) <= 2)
                or re.fullmatch(r'(?:[-*+_]+|>+|#{1,6}|\d+[.)]?)[ \t]*', stripped_last)):
            return text[:line_start]
    i, n = (spans[s][1] + 1 if inside_multiline else line_start), len(text)
    if inside_multiline:
        s += 1
    while i < n:
        while s < len(spans) and spans[s][1] < i:
            s += 1
        if s < len(spans) and spans[s][0] <= i <= spans[s][1]:
            i = spans[s][1] + 1
            s += 1
            continue
        ch = text[i]
        if ch == '`':
            close = text.find('`', i + 1)
            if close == -1:
                return text[:i]
            i = close + 1
            continue
        if ch == '<':
            close = text.find('>', i + 1)
            if close == -1:
                return text[:i]
            i = close + 1
            continue
        if ch in ('*', '_', '~') and i + 1 < n and text[i + 1] == ch:
            close = text.find(ch + ch, i + 2)
            if close == -1:
                return text[:i]
            i = close + 2
            continue
        i += 1
    return text


def _split_paragraphs(text):
    """Split fenced-code-stripped Markdown on blank lines in O(N) linear time.

    CommonMark links and images cannot cross blank lines, so blank lines always separate paragraphs."""
    if not text:
        return [], False
    n = len(text)
    paragraphs, start, i = [], 0, 0
    ended_with_break = False
    while i < n:
        if text[i] == '\n':
            j = i + 1
            while j < n and text[j] in ' \t':
                j += 1
            if j < n and text[j] == '\n':
                piece = text[start:i]
                if piece.strip():
                    paragraphs.append(piece)
                while j < n and text[j] in ' \t\n':
                    j += 1
                start = i = j
                ended_with_break = True
                continue
        if not text[i].isspace():
            ended_with_break = False
        i += 1
    tail = text[start:]
    if tail.strip():
        paragraphs.append(tail)
        ended_with_break = False
    return paragraphs, ended_with_break


def _will_break_on_next_round(text):
    """Whether ``model_broker`` will separate a later round from ``text`` with a blank line.

    Matches ``ModelBroker.respond_v2``: mid-sentence trailing horizontal space (e.g. ``'The price is '``) stays
    joined to the next round, so ``flush_tail`` must not flush it early and break part-index invariance."""
    if not text:
        return False
    if not text[-1].isspace():
        return True
    trimmed = text.rstrip(' \t')
    return trimmed.endswith('\n') or trimmed.rstrip('"\')\u201d\u2019]').endswith(('.', '!', '?', ':'))


def streaming_markdown_parts(markdown, *, final=False, flush_tail=False, size=STREAM_PART_CHARS,
                             min_words=STREAM_MIN_WORDS, min_chars=STREAM_MIN_CHARS):
    """Append-only speech parts from in-flight or completed ``markdown`` (``streamingMarkdownParts`` of the chat page).

    Flushes the first spoken paragraph on its own boundary so a short pre-tool acknowledgment (e.g. ``Working on
    that.``) starts speaking while a tool runs (``flush_tail=True``) and keeps the exact same part index once the
    post-tool answer arrives after ``\\n\\n`` or when ``final=True``, while later paragraphs batch together normally."""
    if not markdown:
        return []
    stripped = _without_code(markdown)
    safe = stripped if final else stable_streaming_markdown(markdown)
    if not safe:
        return []
    tail_held = (not final) and (safe != stripped)
    paragraphs, ended_with_break = _split_paragraphs(safe)
    first_idx, first_spoken, first_trailing_space = None, '', False
    for idx, para in enumerate(paragraphs):
        spoken, trailing_space = _speech_text_with_trailing_space(para)
        if spoken:
            first_idx, first_spoken, first_trailing_space = idx, spoken, trailing_space
            break
    if first_idx is None:
        return []
    has_rest = first_idx + 1 < len(paragraphs)
    first_final = (final or ended_with_break or has_rest
                   or (flush_tail and not tail_held and _will_break_on_next_round(safe)))
    parts = streaming_speech_parts(first_spoken, final=first_final, trailing_space=first_trailing_space,
                                   size=size, min_words=min_words, min_chars=min_chars)
    if has_rest:
        rest_spoken, rest_trailing_space = _speech_text_with_trailing_space('\n\n'.join(paragraphs[first_idx + 1:]))
        if rest_spoken:
            parts.extend(streaming_speech_parts(rest_spoken, final=final, trailing_space=rest_trailing_space,
                                                size=size, min_words=min_words, min_chars=min_chars,
                                                first_part=not parts))
    return parts


def has_running_tool(turn):
    """Whether an in-flight turn currently has an open tool call without a matching tool result."""
    if not isinstance(turn, dict) or turn.get('outcome') != 'incomplete':
        return False
    actions = turn.get('actions')
    if not isinstance(actions, list) or not actions:
        return False
    open_ids, open_anon = set(), 0
    for item in actions:
        if not isinstance(item, dict):
            continue
        kind = item.get('type')
        call_id = item.get('call_id')
        if kind == 'tool_call':
            if call_id:
                open_ids.add(call_id)
            else:
                open_anon += 1
        elif kind == 'tool_result':
            if call_id:
                open_ids.discard(call_id)
            else:
                open_anon = max(0, open_anon - 1)
    return bool(open_ids or open_anon)


def streaming_speech_parts(text, *, final=False, trailing_space=False, size=STREAM_PART_CHARS,
                           min_words=STREAM_MIN_WORDS, min_chars=STREAM_MIN_CHARS, first_part=True,
                           first_size=STREAM_FIRST_PART_CHARS, first_min_words=STREAM_FIRST_MIN_WORDS,
                           first_min_chars=STREAM_FIRST_MIN_CHARS, first_clause_words=STREAM_FIRST_CLAUSE_WORDS,
                           first_clause_chars=STREAM_FIRST_CLAUSE_CHARS):
    """Append-only speech parts for a reply that may still be streaming (``streamingSpeechParts`` of the chat page).

    Starts Part 0 quickly once a short sentence closes (followed by whitespace) or a long opening sentence reaches a
    clause boundary (``,``, ``;``, ``:``, ``—``, ``–``) followed by more text, then batches later parts to
    ``min_words`` / ``min_chars`` (capped at ``size``). Earlier parts stay immutable as more text arrives;
    ``final=True`` flushes the trailing text."""
    if not text:
        return []
    parts, buf, pos = [], '', 0
    fast_first = first_part
    first_cap = min(size, first_size)
    first_words = min(min_words, first_min_words)
    first_chars = min(min_chars, first_min_chars)

    def current_size():
        return first_cap if fast_first and not parts else size

    def flush_overflow(value):
        while len(value) > current_size():
            cap = current_size()
            cut = value.rfind(' ', 0, cap + 1)
            piece = value[:cut if cut > 0 else cap].strip()
            if piece:
                parts.append(piece)
            value = value[cut + 1 if cut > 0 else cap:].lstrip()
        return value

    n = len(text)
    for match in re.finditer(r'[.!?]+|[,;:\u2014\u2013]', text):
        if match.start() < pos:
            continue
        is_sentence = text[match.start()] in '.!?'
        if not is_sentence and (not fast_first or parts):
            continue
        end = match.end()
        while end < n and text[end] in '"\')]\u201d\u2019':
            end += 1
        ws_end = end
        while ws_end < n and text[ws_end].isspace():
            ws_end += 1
        if is_sentence:
            if ws_end == end and not (trailing_space and end == n):
                continue
            sentence = text[pos:end].strip()
            pos = ws_end
            if not sentence:
                continue
            buf = flush_overflow(f'{buf} {sentence}' if buf else sentence)
            need_words = first_words if fast_first and not parts else min_words
            need_chars = first_chars if fast_first and not parts else min_chars
            if buf and len(buf) >= need_chars and len(buf.split()) >= need_words:
                parts.append(buf)
                buf = ''
        else:
            if ws_end == end or ws_end >= n:
                continue
            clause = text[pos:end].strip()
            if not clause:
                continue
            candidate = f'{buf} {clause}' if buf else clause
            if len(candidate) > current_size():
                buf = flush_overflow(candidate)
                pos = ws_end
                continue
            if len(candidate) >= first_clause_chars and len(candidate.split()) >= first_clause_words:
                parts.append(candidate)
                buf = ''
                pos = ws_end

    tail = text[pos:].strip()
    pending = f'{buf} {tail}' if buf and tail else (buf or tail)
    remainder = flush_overflow(pending)
    if final and remainder:
        parts.append(remainder)
    return parts


def reply_text(turn):
    """The text that Listen speaks: a completed or unverified reply without a draft that the agent set aside
    (``replyText`` of the chat page), or '' for any other turn."""
    if not isinstance(turn, dict) or turn.get('outcome') not in ('completed', 'unverified'):
        return ''
    chunks = turn.get('chunks')
    if type(chunks) is not list or any(type(chunk) is not str for chunk in chunks):
        return ''
    aside = turn.get('set_aside')
    aside = aside if type(aside) is int and 0 < aside < len(chunks) else 0
    return ''.join(chunks[aside:])


def streaming_reply_text(turn):
    """The text and completion flag for streaming read-aloud: allows an in-flight (``incomplete``) turn alongside
    completed/unverified turns, omitting any chunks set aside. Returns ``('', True)`` for any other turn."""
    if not isinstance(turn, dict):
        return '', True
    outcome = turn.get('outcome')
    if outcome not in ('incomplete', 'completed', 'unverified'):
        return '', True
    chunks = turn.get('chunks')
    if type(chunks) is not list or any(type(chunk) is not str for chunk in chunks):
        return '', True
    aside = turn.get('set_aside')
    # Streaming permits set_aside == len(chunks) when all draft chunks were set aside before replacement text arrives.
    aside = aside if type(aside) is int and 0 < aside <= len(chunks) else 0
    return ''.join(chunks[aside:]), outcome in ('completed', 'unverified')


def spoken_seconds(text):
    """The estimated seconds of speech of one part, which the allowance counts before the provider call."""
    return max(1, math.ceil(len(text) / CHARS_PER_SECOND))


def voice_checked(value):
    """A provider voice name: 1 to 64 letters, digits and ``_ . : -``, starting with a letter or a digit."""
    if type(value) is not str or not VOICE.match(value):
        raise ProviderDenied('Invalid speech voice.')
    return value


WAKE_GREETING_TEXT = 'How can I help you today?'


def preview_text(voice):
    """Fixed harmless sample sentence for the Account › Read aloud Test voice button (ADR 0305)."""
    label = voice_label(voice)
    return f'Hello, this is {label}.' if label else 'Hello, this is your selected voice.'


def request_checked(request):
    """The closed ``speak`` request of the control plane: the endpoint, one part of speech text and the voice."""
    if type(request) is not dict or set(request) - {'headers'} != REQUEST_FIELDS or request['action'] != 'speak':
        raise ProviderDenied('Invalid speech request.')
    text = request['text']
    if type(text) is not str or not 1 <= len(text) <= PART_CHARS or not text.strip():
        raise ProviderDenied('Invalid speech request.')
    return endpoint_checked(request['endpoint']), text, voice_checked(request['voice'])


def is_mp3(data):
    """Whether the bytes start as MP3 audio: an ID3 tag or an MPEG audio frame header."""
    return data[:3] == b'ID3' or (len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0)


def speak(endpoint, text, voice, credential, *, deadline=DEADLINE_SECONDS, connection=None, headers=None):
    """Send one part of speech text and answer ``{'outcome': 'succeeded', 'audio': <MP3 as base64>}`` or
    ``{'outcome': 'failed', 'failure': <one of FAILURES>}``. Nothing the provider sent is carried out except the
    audio, and only MP3 audio is taken."""
    dialect = speech_dialect(endpoint)
    if dialect == 'elevenlabs':
        body = json.dumps({'text': text, 'model_id': endpoint['model']}).encode()
        path = f'/v1/text-to-speech/{quote(voice, safe="")}?output_format=mp3_44100_128'
        answer = exchange(endpoint, SUFFIX, body, 'application/json', AUDIO_TYPE, credential, MAX_AUDIO_BYTES,
                          deadline=deadline, connection=connection,
                          auth_header=('xi-api-key', credential), path=path)
    elif dialect == 'deepgram':
        body = json.dumps({'text': text}).encode()
        path = f'/v1/speak?model={quote(voice, safe="")}&encoding=mp3'
        answer = exchange(endpoint, SUFFIX, body, 'application/json', AUDIO_TYPE, credential, MAX_AUDIO_BYTES,
                          deadline=deadline, connection=connection,
                          auth_header=('Authorization', 'Token ' + credential), path=path)
    else:
        body = json.dumps({'model': endpoint['model'], 'input': text, 'voice': voice, 'response_format': 'mp3'}).encode()
        answer = exchange(endpoint, SUFFIX, body, 'application/json', AUDIO_TYPE, credential, MAX_AUDIO_BYTES,
                          deadline=deadline, connection=connection, headers=headers)
    del credential
    if 'failure' in answer:
        return answer
    if not answer['data'] or not is_mp3(answer['data']):
        return failure('malformed')
    return {'outcome': 'succeeded', 'audio': base64.b64encode(answer['data']).decode()}


def answer_checked(value):
    """The registry's answer, as the control plane reads it: the audio bytes, or the failure."""
    if type(value) is not dict:
        raise ProviderDenied('Invalid speech answer.')
    if value.get('outcome') == 'succeeded' and set(value) == {'outcome', 'audio'} and type(value['audio']) is str:
        try:
            audio = base64.b64decode(value['audio'], validate=True)
        except (binascii.Error, ValueError):
            raise ProviderDenied('Invalid speech answer.') from None
        if not 1 <= len(audio) <= MAX_AUDIO_BYTES or not is_mp3(audio):
            raise ProviderDenied('Invalid speech answer.')
        return {'outcome': 'succeeded', 'audio': audio}
    if value.get('outcome') == 'failed' and set(value) == {'outcome', 'failure'} and value['failure'] in FAILURES:
        return value
    raise ProviderDenied('Invalid speech answer.')
