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
import re

from .firecracker import ProviderDenied
from .speech_transcription import DEADLINE_SECONDS, FAILURES, endpoint_checked, exchange, failure

# One part of a reply's speech text. A short part starts the audio soon; the browser asks for the next part while
# this one plays. OpenAI accepts at most 4096 characters, and a part stays far below that.
PART_CHARS = 400
# Streaming read-aloud: emit a settled part once a complete sentence reaches these bounds, keeping parts append-only.
STREAM_PART_CHARS = 240
STREAM_MIN_WORDS = 8
STREAM_MIN_CHARS = 40
# The audio of one part: about 30 seconds of speech is less than 1 MiB of MP3; a larger answer is not that audio.
MAX_AUDIO_BYTES = 2 * 1024 * 1024
# The parts of one reply that the edge serves; a reply of 128 KiB is at most about 330 parts.
MAX_PARTS = 512
# The allowance counts estimated spoken seconds before the call: about 15 characters a second (150 words a minute).
CHARS_PER_SECOND = 15
SUFFIX = 'audio/speech'
AUDIO_TYPE = 'audio/mpeg'
REQUEST_FIELDS = {'action', 'tenant', 'endpoint', 'text', 'voice'}
# Suggestions only; the administrator names the model and the voice that the endpoint serves.
SUGGESTED_MODELS = {'openai-api': 'gpt-4o-mini-tts', 'openai': 'tts-1'}
SUGGESTED_VOICE = 'alloy'
VOICE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z')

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


def speech_text(markdown):
    """The speech text of a reply's markdown: the rules of ``speechText`` in the chat page (``read-aloud.tsx``).
    Code blocks, URLs, file paths, identifiers, hashes and emoji are silent; a link reads as its text; a table reads
    as its header cells; a colon at the end of a line becomes a stop."""
    a, m = re.ASCII, re.MULTILINE
    text = _without_code(markdown)
    text = re.sub(r'^\|.*\|[ \t]*$(?:\n\|.*\|[ \t]*$)*', _table, text, flags=m)
    text = re.sub(r'!\[[^\]]*\]\([^)]*\)', ' ', text)
    text = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', text)
    text = re.sub(r'`([^`\n]+)`', _inline_code, text)
    text = re.sub(r'\b(?:https?|ftp|file)://\S+|\bwww\.\S+', ' ', text, flags=a | re.IGNORECASE)
    text = re.sub(r'(?:^|\s)(?:~|\.{1,2})?/[\w.-]+(?:/[\w.-]+)+', ' ', text, flags=a)
    text = re.sub(r'\b[\w-]+(?:/[\w.-]+)+\.\w{1,5}\b', ' ', text, flags=a)
    text = re.sub(r'\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,}\b', ' ', text, flags=a | re.IGNORECASE)
    text = re.sub(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', ' ', text,
                  flags=a | re.IGNORECASE)
    text = _EMOJI.sub(' ', text)
    text = re.sub(r'<[^>\n]+>', ' ', text)
    text = re.sub(r':[ \t]*$', '.', text, flags=m)
    text = re.sub(r'^[ \t]*(\d+)[.)][ \t]+', r'\1, ', text, flags=m | a)
    text = re.sub(r'^[ \t]*(?:[-*+]|>+|#{1,6})[ \t]+', '', text, flags=m)
    text = re.sub(r'^[ \t]*(?:-{3,}|\*{3,}|_{3,})[ \t]*$', '', text, flags=m)
    text = re.sub(r'(\*\*|__|\*|_|~~)(?=\S)([^\n]*?\S)\1', r'\2', text)
    text = re.sub(r'[ \t]+$', '', text, flags=m)
    text = re.sub(r'([^.!?,;:\n])\n', r'\1.\n', text)
    text = re.sub(r'\s+', ' ', text)
    text = re.sub(r'\s+([.,!?;])', r'\1', text)
    text = re.sub(r'([.!?])(?:\s*[.,])+', r'\1', text)
    text = re.sub(r'^[\s.,;]+', '', text)
    return text.strip()


def settled_markdown(markdown):
    """The part of a streaming reply whose speech text can no longer change (``settledMarkdown`` of the chat page).
    Completing a Markdown construct can remove text that was already there: an image's description goes once its
    ``](url)`` arrives. So a reply that is still streaming is cut before the first construct that is still open: a
    link or image without its closing ``)``, and on the last line, which is still being written, inline code, a tag,
    or bold or strikethrough without their closing marks. The complete reply is spoken as it is."""
    # Fenced code is silent, so a mark inside it opens nothing; the mask keeps every index.
    masked, fence = [], None
    for line in markdown.split('\n'):
        if fence is not None:
            close = _FENCE_CLOSE.match(line)
            if close and close.group(1)[0] == fence[0] and len(close.group(1)) >= len(fence):
                fence = None
            masked.append(' ' * len(line))
            continue
        opened = _FENCE_OPEN.match(line)
        if opened:
            fence = opened.group(2)
        masked.append(' ' * len(line) if opened else line)
    text = '\n'.join(masked)
    cut = len(text)
    at = text.find('[')
    while at >= 0:
        close, depth = -1, 0
        for index in range(at, len(text)):
            if text[index] == '[':
                depth += 1
            elif text[index] == ']':
                depth -= 1
                if depth == 0:
                    close = index
                    break
        if close < 0 or close == len(text) - 1 or (text[close + 1] == '(' and text.find(')', close + 2) < 0):
            cut = at - 1 if at > 0 and text[at - 1] == '!' else at
            break
        at = text.find('[', at + 1)
    # The last line is still being written. A cut inside a closed span leaves its opening mark open, so check again
    # up to the new cut until it stays.
    line_start, previous = text.rfind('\n') + 1, -1
    while cut > line_start and cut != previous:
        previous = cut
        line = text[line_start:cut]
        tag = line.rfind('<')
        if tag >= 0 and line.find('>', tag) < 0:
            cut = line_start + tag
        for mark in ('`', '**', '~~'):
            found, index = [], line.find(mark)
            while index >= 0:
                found.append(index)
                index = line.find(mark, index + len(mark))
            if len(found) % 2:
                cut = min(cut, line_start + found[-1])
    return markdown[:cut]


def streaming_speech_text(markdown, final):
    """The speech text of a reply that may still be streaming. After a cut, an ellipsis stands for the open construct:
    a sentence that ends before it with a space is complete, and the ellipsis stays in the unsettled tail, which is
    never spoken. It takes no space of its own, so ``v3.`` before ``**1**`` is not a sentence end."""
    if final:
        return speech_text(markdown)
    settled = settled_markdown(markdown)
    return speech_text(settled + '\u2026' if len(settled) < len(markdown) else settled)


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


def streaming_speech_parts(text, *, final=False, size=STREAM_PART_CHARS,
                           min_words=STREAM_MIN_WORDS, min_chars=STREAM_MIN_CHARS):
    """Append-only speech parts for a reply that may still be streaming (``streamingSpeechParts`` of the chat page).

    While ``final`` is False, only complete sentences followed by more text (or a pending buffer over ``size``
    characters) emit parts, once the buffered text reaches at least ``min_words`` words and ``min_chars`` characters.
    Earlier parts stay immutable as more text arrives; ``final=True`` flushes the trailing text."""
    if not text:
        return []
    parts, buf, pos = [], '', 0

    def flush_overflow(value):
        while len(value) > size:
            cut = value.rfind(' ', 0, size + 1)
            piece = value[:cut if cut > 0 else size].strip()
            if piece:
                parts.append(piece)
            value = value[cut + 1 if cut > 0 else size:].lstrip()
        return value

    n = len(text)
    for match in re.finditer(r'[.!?]+', text):
        end = match.end()
        while end < n and text[end] in '"\')]':
            end += 1
        ws_end = end
        while ws_end < n and text[ws_end].isspace():
            ws_end += 1
        if ws_end == end or ws_end >= n:
            continue
        sentence = text[pos:end].strip()
        pos = ws_end
        if not sentence:
            continue
        buf = flush_overflow(f'{buf} {sentence}' if buf else sentence)
        if buf and len(buf) >= min_chars and len(buf.split()) >= min_words:
            parts.append(buf)
            buf = ''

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


def request_checked(request):
    """The closed ``speak`` request of the control plane: the endpoint, one part of speech text and the voice."""
    if type(request) is not dict or set(request) != REQUEST_FIELDS or request['action'] != 'speak':
        raise ProviderDenied('Invalid speech request.')
    text = request['text']
    if type(text) is not str or not 1 <= len(text) <= PART_CHARS or not text.strip():
        raise ProviderDenied('Invalid speech request.')
    return endpoint_checked(request['endpoint']), text, voice_checked(request['voice'])


def is_mp3(data):
    """Whether the bytes start as MP3 audio: an ID3 tag or an MPEG audio frame header."""
    return data[:3] == b'ID3' or (len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0)


def speak(endpoint, text, voice, credential, *, deadline=DEADLINE_SECONDS, connection=None):
    """Send one part of speech text and answer ``{'outcome': 'succeeded', 'audio': <MP3 as base64>}`` or
    ``{'outcome': 'failed', 'failure': <one of FAILURES>}``. Nothing the provider sent is carried out except the
    audio, and only MP3 audio is taken."""
    body = json.dumps({'model': endpoint['model'], 'input': text, 'voice': voice, 'response_format': 'mp3'}).encode()
    answer = exchange(endpoint, SUFFIX, body, 'application/json', AUDIO_TYPE, credential, MAX_AUDIO_BYTES,
                      deadline=deadline, connection=connection)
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
