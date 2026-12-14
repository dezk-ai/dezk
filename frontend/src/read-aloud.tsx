/* ADR 0305 section 4 and 4a: read-aloud with the browser's own speech synthesis.
 *
 * "Listen" on an agent reply and "Auto-read replies" speak the reply with a browser voice. Dezk makes no network call
 * for it. A local voice speaks on the device; an online voice sends the reply text to the browser vendor, so the voice
 * list marks it. The company setting "Browser voices" (local and online, local only, or off) limits the list; it is an
 * application guard, not a boundary.
 *
 * The member's voice, speed and Auto-read choice are a preference of this browser, kept under the member's own
 * local storage key; the server keeps none of them.
 * Speech stops when the member records, types, switches conversation, presses Stop reading, or leaves the page.
 * A browser speaks only after a tap on the page, so turning Auto-read on and each Send start an empty utterance.
 *
 * Slice 2: a company can choose its provider voice instead. Then Listen and Auto-read play audio that the host makes
 * from the stored reply with the company's key, one part after another (platformSpeechRead, /chat/speech), under the
 * same stop and tap rules; the browser voices are not used. The host, not this page, decides the text it speaks. */
import {createPortal} from 'react-dom';
import {createRoot} from 'react-dom/client';
import {useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore} from 'react';
import {FENCE_OPEN, fenceCloses} from './markdown';
import {ensureAecOutput, resumeAecOutput, setReadingDucked} from './voice-aec';
import {WAKE_PHRASE, isValidWakePhrase, normalizeWakePhrase} from './wake-match';
import {setWakeTemplatesOwner} from './wake-templates';

export type BrowserVoices = 'local_and_online' | 'local_only' | 'off';
type Preferences = {voice?: string; providerVoice?: string; rate?: number; auto?: boolean; send?: boolean;
  sendDelay?: number; pause?: number; noSpeech?: number; interrupt?: boolean; wake?: boolean; wakePhrase?: string};

const synth: SpeechSynthesis | null = typeof window !== 'undefined' && 'speechSynthesis' in window
  && typeof SpeechSynthesisUtterance !== 'undefined' ? window.speechSynthesis : null;
// Some browsers stop a long utterance, so the text is spoken in sentence parts of about this many characters.
export const PART_CHARS = 200;
// Streaming read-aloud: start Part 0 quickly on the first short sentence or clause, then batch later parts.
export const STREAM_PART_CHARS = 240, STREAM_MIN_WORDS = 8, STREAM_MIN_CHARS = 40;
export const STREAM_FIRST_PART_CHARS = 120, STREAM_FIRST_MIN_WORDS = 3, STREAM_FIRST_MIN_CHARS = 15;
export const STREAM_FIRST_CLAUSE_WORDS = 6, STREAM_FIRST_CLAUSE_CHARS = 32;
export const RATES = [0.8, 0.9, 1, 1.1, 1.25, 1.5];
export const SEND_DELAYS = [1, 2, 3, 5];
export const PAUSE_SECONDS = [1, 1.5, 2, 3, 4];
export const NO_SPEECH_SECONDS = [15, 30, 60, 120];
export const DEFAULT_SEND_DELAY = 2, DEFAULT_PAUSE = 1.5, DEFAULT_NO_SPEECH = 30;

let policy: BrowserVoices = 'off', owner = '', generation = 0, speaking: string | null = null, startedAt = 0;
// Slice 2: the company's provider voice reads replies in place of a browser voice.
let provider = false;
let companyVoiceName = '';
let companyVoiceChoices: string[] = [];
// The plain sentence of the last provider reading that failed, shown beside its Listen control.
let problem: {key: string; text: string} | null = null;
type Reply = {text: string; key: string; conversation: string};
type StreamReply = {
  key: string; conversation: string; markdown: string; aside: number; final: boolean; toolRunning: boolean;
  nextPart: number; suppressed: boolean;
  cachedMarkdown?: string; cachedFinal?: boolean; cachedToolRunning?: boolean; cachedParts?: string[];
};
function streamParts(entry: StreamReply): string[] {
  if (entry.cachedParts && entry.cachedMarkdown === entry.markdown
      && entry.cachedFinal === entry.final && entry.cachedToolRunning === entry.toolRunning) {
    return entry.cachedParts;
  }
  const parts = streamingMarkdownParts(entry.markdown, entry.final, entry.toolRunning);
  entry.cachedMarkdown = entry.markdown;
  entry.cachedFinal = entry.final;
  entry.cachedToolRunning = entry.toolRunning;
  entry.cachedParts = parts;
  return parts;
}
// The automatic replies of the open conversation, in the order they completed, and the one that is spoken now.
let queue: Reply[] = [];
let automatic: Reply | null = null;
let activeStream: StreamReply | null = null;
let wakeStream: (() => void) | null = null;
let latestReply: Reply | null = null;
let version = 0;
const listeners = new Set<() => void>();
function changed() { version++; listeners.forEach(listener => listener()); }
function subscribe(listener: () => void) { listeners.add(listener); return () => { listeners.delete(listener); }; }
export function subscribeReadAloud(listener: () => void) { return subscribe(listener); }

/* The speech text of a reply's markdown, after the rules of the Hermes desktop app (sanitizeTextForSpeech).
 * Code blocks, URLs, file paths, identifiers, hashes and emoji are silent; a link reads as its text; a table reads as
 * its header cells; a colon at the end of a line becomes a stop. Silence, not an English placeholder word, keeps the
 * speech right for a voice in another language. */
function speechTextWithTrailingSpace(markdown: string): {text: string; trailingSpace: boolean} {
  const sanitized = withoutCode(markdown)
    .replace(/^\|.*\|[ \t]*$(?:\n^\|.*\|[ \t]*$)*/gm, block => {
      const head = block.split('\n')[0].split('|').map(cell => cell.trim()).filter(Boolean);
      return '\n' + head.join(', ') + '.\n';
    })
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/`([^`\n]+)`/g, (_, code: string) => /[/\\._:=()<>{}\[\]]|\d{3,}/.test(code) ? ' ' : code)
    .replace(/\b(?:https?|ftp|file):\/\/\S+|\bwww\.\S+/gi, ' ')
    .replace(/(?:^|\s)(?:~|\.{1,2})?\/[\w.-]+(?:\/[\w.-]+)+/g, ' ')
    .replace(/\b[\w-]+(?:\/[\w.-]+)+\.\w{1,5}\b/g, ' ')
    .replace(/\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,}\b/gi, ' ')
    .replace(/\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi, ' ')
    .replace(/[\p{Extended_Pictographic}\u{FE0F}\u{200D}\u{20E3}]/gu, ' ')
    .replace(/<[^>\n]+>/g, ' ')
    .replace(/:[ \t]*$/gm, '.')
    .replace(/^[ \t]*(\d+)[.)][ \t]+/gm, '$1, ')
    .replace(/^[ \t]*(?:[-*+]|>+|#{1,6})[ \t]+/gm, '')
    .replace(/^[ \t]*(?:-{3,}|\*{3,}|_{3,})[ \t]*$/gm, '')
    .replace(/(\*\*|__|\*|_|~~)(?=\S)([^\n]*?\S)\1/g, '$2');
  const trailingSpace = /[.!?]["')\]\u201d\u2019]*\s+$/.test(sanitized);
  const text = sanitized
    .replace(/[ \t]+$/gm, '')
    .replace(/([^.!?,;:\n])\n/g, '$1.\n')
    .replace(/\s+/g, ' ')
    .replace(/\s+([.,!?;])/g, '$1')
    .replace(/([.!?])(?:\s*[.,])+/g, '$1')
    .replace(/^[\s.,;]+/, '')
    .trim();
  return {text, trailingSpace};
}

export function speechText(markdown: string): string {
  return speechTextWithTrailingSpace(markdown).text;
}

/* The text without its fenced code blocks, by the rules of the chat's own renderer (markdown.js): backtick and tilde
 * fences, closed by at least as many of the same mark, or open to the end of the reply. */
function withoutCode(markdown: string) {
  const kept: string[] = [];
  let fence: string | null = null;
  for (const line of markdown.split('\n')) {
    if (fence !== null) { if (fenceCloses(line, fence)) fence = null; continue; }
    const open = FENCE_OPEN.exec(line);
    if (open) { fence = open[2]; kept.push(''); continue; }
    kept.push(line);
  }
  return kept.join('\n');
}

/* The text in sentence parts of at most about PART_CHARS characters; a longer sentence is cut at a space. */
export function speechParts(text: string, size = PART_CHARS): string[] {
  const sentences = text.match(/[^.!?]+(?:[.!?]+|$)\s*/g) || [], parts: string[] = [];
  let current = '';
  const push = (value: string) => { if (value.trim()) parts.push(value.trim()); };
  for (let sentence of sentences) {
    if (current && (current + sentence).length > size) { push(current); current = ''; }
    while (sentence.length > size) {
      const cut = sentence.lastIndexOf(' ', size);
      push(current + sentence.slice(0, cut > 0 ? cut : size)); current = '';
      sentence = sentence.slice(cut > 0 ? cut + 1 : size);
    }
    current += sentence;
  }
  push(current);
  return parts;
}

/* Prefix of in-flight markdown with no unclosed Markdown constructs that later tokens could remove.
 * Mirrors stable_streaming_markdown in workspaces/speech_output.py and runs in O(N) linear time. */
export function stableStreamingMarkdown(markdown: string): string {
  if (!markdown) return '';
  let text = withoutCode(markdown);
  const spans: [number, number][] = [];
  let i = 0;
  const len = text.length;
  while (i < len) {
    const ch = text[i];
    if (ch === '`') {
      const nl = text.indexOf('\n', i + 1);
      const close = text.indexOf('`', i + 1);
      if (close !== -1 && (nl === -1 || close < nl)) { i = close + 1; continue; }
    }
    if (ch === '[' || (ch === '!' && i + 1 < len && text[i + 1] === '[')) {
      const openEnd = ch === '!' ? i + 2 : i + 1;
      const close = text.indexOf(']', openEnd);
      if (close === -1 || close + 1 >= len) { text = text.slice(0, i); break; }
      if (text[close + 1] === '(') {
        const end = text.indexOf(')', close + 2);
        if (end === -1) { text = text.slice(0, i); break; }
        spans.push([i, end]);
        i = end + 1;
        continue;
      }
      i = close + 1;
      continue;
    }
    i++;
  }
  const lineStart = text.lastIndexOf('\n') + 1;
  let s = 0;
  while (s < spans.length && spans[s][1] < lineStart) s++;
  const insideMultiline = s < spans.length && spans[s][0] < lineStart;
  if (!insideMultiline) {
    const strippedLast = text.slice(lineStart).replace(/^[ \t]+/, '');
    if (strippedLast.startsWith('|')
        || (/^[`~]{1,2}$/.test(strippedLast))
        || /^(?:[-*+_]+|>+|#{1,6}|\d+[.)]?)[ \t]*$/.test(strippedLast)) return text.slice(0, lineStart);
  }
  i = insideMultiline ? spans[s++][1] + 1 : lineStart;
  const n = text.length;
  while (i < n) {
    while (s < spans.length && spans[s][1] < i) s++;
    if (s < spans.length && spans[s][0] <= i && i <= spans[s][1]) {
      i = spans[s++][1] + 1;
      continue;
    }
    const ch = text[i];
    if (ch === '`') {
      const close = text.indexOf('`', i + 1);
      if (close === -1) return text.slice(0, i);
      i = close + 1;
      continue;
    }
    if (ch === '<') {
      const close = text.indexOf('>', i + 1);
      if (close === -1) return text.slice(0, i);
      i = close + 1;
      continue;
    }
    if ((ch === '*' || ch === '_' || ch === '~') && i + 1 < n && text[i + 1] === ch) {
      const close = text.indexOf(ch + ch, i + 2);
      if (close === -1) return text.slice(0, i);
      i = close + 2;
      continue;
    }
    i++;
  }
  return text;
}

/* Split fenced-code-stripped Markdown on blank lines in O(N) linear time (CommonMark links never cross blank lines).
 * Mirrors _split_paragraphs in workspaces/speech_output.py. */
function splitParagraphs(text: string): {paragraphs: string[]; endedWithBreak: boolean} {
  if (!text) return {paragraphs: [], endedWithBreak: false};
  const n = text.length;
  const paragraphs: string[] = [];
  let start = 0, endedWithBreak = false, i = 0;
  while (i < n) {
    if (text[i] === '\n') {
      let j = i + 1;
      while (j < n && (text[j] === ' ' || text[j] === '\t')) j++;
      if (j < n && text[j] === '\n') {
        const piece = text.slice(start, i);
        if (piece.trim()) paragraphs.push(piece);
        while (j < n && (text[j] === ' ' || text[j] === '\t' || text[j] === '\n')) j++;
        start = i = j;
        endedWithBreak = true;
        continue;
      }
    }
    if (!/\s/.test(text[i])) endedWithBreak = false;
    i++;
  }
  const tail = text.slice(start);
  if (tail.trim()) { paragraphs.push(tail); endedWithBreak = false; }
  return {paragraphs, endedWithBreak};
}

/* Whether model_broker will separate a later round from `text` with a blank line (matches _will_break_on_next_round). */
function willBreakOnNextRound(text: string): boolean {
  if (!text) return false;
  if (!/\s/.test(text[text.length - 1])) return true;
  const trimmed = text.replace(/[ \t]+$/, '');
  return trimmed.endsWith('\n') || /[.!?:]["')\]\u201d\u2019]*$/.test(trimmed);
}

/* Append-only speech parts from in-flight or completed markdown (matches workspaces/speech_output.py).
 * Flushes the first spoken paragraph on its own boundary so a short pre-tool acknowledgment starts speaking while a
 * tool runs (`flushTail = true`) and keeps the exact same part index once the post-tool answer arrives after `\n\n`
 * or when `final = true`, while later paragraphs batch together normally. */
export function streamingMarkdownParts(markdown: string, final = false, flushTail = false, size = STREAM_PART_CHARS,
  minWords = STREAM_MIN_WORDS, minChars = STREAM_MIN_CHARS): string[] {
  if (!markdown) return [];
  const stripped = withoutCode(markdown);
  const safe = final ? stripped : stableStreamingMarkdown(markdown);
  if (!safe) return [];
  const tailHeld = !final && safe !== stripped;
  const {paragraphs, endedWithBreak} = splitParagraphs(safe);
  let firstIdx = -1, firstSpoken = '', firstTrailingSpace = false;
  for (let idx = 0; idx < paragraphs.length; idx++) {
    const {text: spoken, trailingSpace} = speechTextWithTrailingSpace(paragraphs[idx]);
    if (spoken) { firstIdx = idx; firstSpoken = spoken; firstTrailingSpace = trailingSpace; break; }
  }
  if (firstIdx < 0) return [];
  const hasRest = firstIdx + 1 < paragraphs.length;
  const firstFinal = final || endedWithBreak || hasRest || (flushTail && !tailHeld && willBreakOnNextRound(safe));
  const parts = streamingSpeechParts(firstSpoken, firstFinal, size, minWords, minChars, firstTrailingSpace, true);
  if (hasRest) {
    const {text: restSpoken, trailingSpace: restTrailingSpace} = speechTextWithTrailingSpace(paragraphs.slice(firstIdx + 1).join('\n\n'));
    if (restSpoken) parts.push(...streamingSpeechParts(restSpoken, final, size, minWords, minChars, restTrailingSpace, parts.length === 0));
  }
  return parts;
}

/* Append-only speech parts for a reply that may still be streaming (matches workspaces/speech_output.py).
 * Starts Part 0 quickly on the first short sentence (closed by whitespace) or clause boundary (`,`, `;`, `:`, `—`, `–`)
 * followed by more text, then batches later parts to `minWords` / `minChars` (capped at `size`). Earlier parts stay
 * immutable as more text arrives; `final = true` flushes the trailing text. */
export function streamingSpeechParts(text: string, final = false, size = STREAM_PART_CHARS,
  minWords = STREAM_MIN_WORDS, minChars = STREAM_MIN_CHARS, trailingSpace = false, firstPart = true,
  firstSize = STREAM_FIRST_PART_CHARS, firstMinWords = STREAM_FIRST_MIN_WORDS,
  firstMinChars = STREAM_FIRST_MIN_CHARS, firstClauseWords = STREAM_FIRST_CLAUSE_WORDS,
  firstClauseChars = STREAM_FIRST_CLAUSE_CHARS): string[] {
  if (!text) return [];
  const parts: string[] = [];
  let buf = '', pos = 0;
  const firstCap = Math.min(size, firstSize);
  const firstWords = Math.min(minWords, firstMinWords);
  const firstChars = Math.min(minChars, firstMinChars);
  const currentSize = () => (firstPart && parts.length === 0 ? firstCap : size);
  const flushOverflow = (value: string) => {
    while (value.length > currentSize()) {
      const cap = currentSize();
      const cut = value.lastIndexOf(' ', cap);
      const piece = value.slice(0, cut > 0 ? cut : cap).trim();
      if (piece) parts.push(piece);
      value = value.slice(cut > 0 ? cut + 1 : cap).trimStart();
    }
    return value;
  };
  const n = text.length;
  for (const match of text.matchAll(/[.!?]+|[,;:\u2014\u2013]/g)) {
    const start = match.index ?? 0;
    if (start < pos) continue;
    const isSentence = '.!?'.includes(text[start]);
    if (!isSentence && (!firstPart || parts.length > 0)) continue;
    let end = start + match[0].length;
    while (end < n && '"\')]\u201d\u2019'.includes(text[end])) end++;
    let wsEnd = end;
    while (wsEnd < n && /\s/.test(text[wsEnd])) wsEnd++;
    if (isSentence) {
      if (wsEnd === end && !(trailingSpace && end === n)) continue;
      const sentence = text.slice(pos, end).trim();
      pos = wsEnd;
      if (!sentence) continue;
      buf = flushOverflow(buf ? `${buf} ${sentence}` : sentence);
      const needWords = firstPart && parts.length === 0 ? firstWords : minWords;
      const needChars = firstPart && parts.length === 0 ? firstChars : minChars;
      if (buf && buf.length >= needChars && buf.split(/\s+/).filter(Boolean).length >= needWords) {
        parts.push(buf);
        buf = '';
      }
    } else {
      if (wsEnd === end || wsEnd >= n) continue;
      const clause = text.slice(pos, end).trim();
      if (!clause) continue;
      const candidate = buf ? `${buf} ${clause}` : clause;
      if (candidate.length > currentSize()) {
        buf = flushOverflow(candidate);
        pos = wsEnd;
        continue;
      }
      if (candidate.length >= firstClauseChars && candidate.split(/\s+/).filter(Boolean).length >= firstClauseWords) {
        parts.push(candidate);
        buf = '';
        pos = wsEnd;
      }
    }
  }
  const tail = text.slice(pos).trim();
  const pending = buf && tail ? `${buf} ${tail}` : (buf || tail);
  const remainder = flushOverflow(pending);
  if (final && remainder) parts.push(remainder);
  return parts;
}

function storageKey() { return 'dezk.read-aloud.' + (owner || 'member'); }
function preferences(): Preferences {
  try {
    const value = JSON.parse(localStorage.getItem(storageKey()) || '{}');
    return value && typeof value === 'object' ? value : {};
  } catch { return {}; }
}
function savePreferences(change: Preferences) {
  try { localStorage.setItem(storageKey(), JSON.stringify({...preferences(), ...change})); } catch { /* this page only */ }
  changed();
}

/* Whether this member's dictation sends itself when the microphone is released (owner 2026-12-06). It is kept with
 * the read-aloud choices, per member on this device, and is off until the member turns it on. */
export function sendsDictation() { return preferences().send === true; }
export function setSendsDictation(on: boolean) { savePreferences({send: on}); }
export function useSendsDictation() { useSyncExternalStore(subscribe, () => version); return sendsDictation(); }

/* ADR 0312: always-on local wake-word standby preference, per member on this device; off until explicitly enabled. */
export function wakeWordEnabled() { return preferences().wake === true; }
export function setWakeWordEnabled(on: boolean) { savePreferences({wake: on}); }
export function useWakeWordEnabled() { useSyncExternalStore(subscribe, () => version); return wakeWordEnabled(); }
export function wakePhrase(): string {
  const saved = preferences().wakePhrase;
  return typeof saved === 'string' && isValidWakePhrase(saved) ? normalizeWakePhrase(saved) : WAKE_PHRASE;
}
export function setWakePhrase(raw: string): string {
  const clean = normalizeWakePhrase(raw);
  const next = !clean || clean.toLowerCase() === WAKE_PHRASE.toLowerCase() || !isValidWakePhrase(clean) ? '' : clean;
  savePreferences({wakePhrase: next || undefined});
  return next || WAKE_PHRASE;
}
export function useWakePhrase() { useSyncExternalStore(subscribe, () => version); return wakePhrase(); }

function numericChoice(value: unknown, allowed: readonly number[], fallback: number): number {
  return typeof value === 'number' && allowed.includes(value) ? value : fallback;
}
export function readRate() { return numericChoice(preferences().rate, RATES, 1); }
export function setReadRate(rate: number) {
  const next = numericChoice(rate, RATES, 1);
  savePreferences({rate: next});
  if (player && speaking !== null) player.playbackRate = next;
}
export function sendDelaySeconds() { return numericChoice(preferences().sendDelay, SEND_DELAYS, DEFAULT_SEND_DELAY); }
export function setSendDelaySeconds(seconds: number) { savePreferences({sendDelay: numericChoice(seconds, SEND_DELAYS, DEFAULT_SEND_DELAY)}); }
export function useSendDelaySeconds() { useSyncExternalStore(subscribe, () => version); return sendDelaySeconds(); }
export function pauseSeconds() { return numericChoice(preferences().pause, PAUSE_SECONDS, DEFAULT_PAUSE); }
export function setPauseSeconds(seconds: number) { savePreferences({pause: numericChoice(seconds, PAUSE_SECONDS, DEFAULT_PAUSE)}); }
export function usePauseSeconds() { useSyncExternalStore(subscribe, () => version); return pauseSeconds(); }
export function noSpeechSeconds() { return numericChoice(preferences().noSpeech, NO_SPEECH_SECONDS, DEFAULT_NO_SPEECH); }
export function setNoSpeechSeconds(seconds: number) { savePreferences({noSpeech: numericChoice(seconds, NO_SPEECH_SECONDS, DEFAULT_NO_SPEECH)}); }
export function useNoSpeechSeconds() { useSyncExternalStore(subscribe, () => version); return noSpeechSeconds(); }
export function interruptsReading() { return preferences().interrupt !== false; }
export function setInterruptsReading(on: boolean) { savePreferences({interrupt: on}); }
export function useInterruptsReading() { useSyncExternalStore(subscribe, () => version); return interruptsReading(); }
export function readingStartedAt() { return startedAt; }
export function setAutoRead(on: boolean) {
  savePreferences({auto: on});
  if (on) {
    if (voiceOn && !modeReads) { modeReads = true; changed(); }
    primeSpeech();
  } else {
    const wasSpeaking = speaking !== null;
    if (modeReads) { modeReads = false; changed(); }
    stopReading(false);
    // Voice mode stays on with read-back off: the microphone listens now instead of after the cut reading.
    if (voiceOn && wasSpeaking) replyRead();
  }
}

/* The voices that the company setting lets this page offer, in the browser's order. */
export function offeredVoices(): SpeechSynthesisVoice[] {
  if (!synth || policy === 'off') return [];
  const all = synth.getVoices();
  return policy === 'local_only' ? all.filter(voice => voice.localService) : all;
}

/* The voices in the order of the Account list: those of the browser language first, then those of the same language
 * in another region, then the rest; each group keeps the browser's order. */
export function listedVoices(voices: SpeechSynthesisVoice[], language = typeof navigator !== 'undefined' ? navigator.language : 'en') {
  const lang = (language || 'en').toLowerCase(), primary = lang.split('-')[0];
  const rank = (voice: SpeechSynthesisVoice) => {
    const tag = voice.lang.toLowerCase().replace('_', '-');
    return tag === lang ? 0 : tag.split('-')[0] === primary ? 1 : 2;
  };
  return voices.map((voice, index) => ({voice, index})).sort((a, b) => rank(a.voice) - rank(b.voice) || a.index - b.index)
    .map(item => item.voice);
}

/* The default voice: a local voice in the browser language; else the browser default voice; else a voice in that
 * language; else the first voice offered. */
export function defaultVoice(voices: SpeechSynthesisVoice[], language = typeof navigator !== 'undefined' ? navigator.language : 'en') {
  const lang = (language || 'en').toLowerCase(), primary = lang.split('-')[0];
  const speaks = (voice: SpeechSynthesisVoice, exact: boolean) => {
    const tag = voice.lang.toLowerCase().replace('_', '-');
    return exact ? tag === lang : tag.split('-')[0] === primary;
  };
  return voices.find(voice => voice.localService && speaks(voice, true))
    || voices.find(voice => voice.localService && speaks(voice, false))
    || voices.find(voice => voice.default)
    || voices.find(voice => speaks(voice, false))
    || voices[0] || null;
}

export function chosenVoice(): SpeechSynthesisVoice | null {
  const voices = offeredVoices(), saved = preferences().voice;
  return voices.find(voice => voice.voiceURI === saved) || defaultVoice(voices);
}

export function setReadAloudCompany(value: BrowserVoices | undefined, member: string, providerVoice = false,
  voiceName = '', voiceChoices: readonly string[] = []) {
  const next = value === 'local_only' || value === 'local_and_online' ? value : 'off';
  const nextName = providerVoice && typeof voiceName === 'string' ? voiceName.trim() : '';
  const nextChoices = providerVoice && Array.isArray(voiceChoices)
    ? voiceChoices.filter((item): item is string => typeof item === 'string' && Boolean(item.trim()))
    : [];
  const sameChoices = nextChoices.length === companyVoiceChoices.length
    && nextChoices.every((item, idx) => item === companyVoiceChoices[idx]);
  if (next === policy && member === owner && providerVoice === provider
      && nextName === companyVoiceName && sameChoices) return;
  if (providerVoice !== provider) stopReading();
  policy = next; owner = member; provider = providerVoice;
  companyVoiceName = nextName; companyVoiceChoices = nextChoices;
  setWakeTemplatesOwner(member);
  if (!readAloudOffered()) stopReading();
  changed();
}

export function syncReadAloudCompany(value: BrowserVoices | undefined, providerVoice = false,
  voiceName = '', voiceChoices: readonly string[] = []) {
  setReadAloudCompany(value, owner, providerVoice, voiceName, voiceChoices);
}

export function providerVoiceChoices(): string[] { return companyVoiceChoices; }
export function defaultProviderVoice(): string { return companyVoiceName; }
export function providerVoiceOverride(): string {
  const saved = preferences().providerVoice;
  return typeof saved === 'string' && companyVoiceChoices.includes(saved) ? saved : '';
}
export function chosenProviderVoice(): string { return providerVoiceOverride() || companyVoiceName; }
export function setProviderVoiceChoice(voice: string) {
  const clean = voice.trim();
  const next = clean && companyVoiceChoices.includes(clean) ? clean : undefined;
  savePreferences({providerVoice: next});
}
export function useProviderVoiceChoice() {
  useSyncExternalStore(subscribe, () => version);
  return {selected: providerVoiceOverride(), active: chosenProviderVoice(), defaultVoice: companyVoiceName, choices: companyVoiceChoices};
}

/* Whether this page offers read-aloud: the browser has speech synthesis, the company allows browser voices, and at
 * least one allowed voice exists. */
/* Whether this browser has speech synthesis at all. */
export function readAloudSupported() { return synth !== null || provider; }
export function readAloudOffered() { return provider || offeredVoices().length > 0; }
export function providerVoice() { return provider; }
/* Voice mode (dictation.tsx) reads each reply too, whatever the member's saved Auto-read choice, until the member
 * turns read-back off in it. `voiceOn` is whether voice mode is on; `modeReads` is whether it reads the replies. */
let voiceOn = false, modeReads = false;
export function autoRead() { return readAloudOffered() && (modeReads || preferences().auto === true); }
export function setModeReading(on: boolean) {
  if (voiceOn === on && modeReads === on) return;
  voiceOn = on; modeReads = on;
  if (!on && preferences().auto !== true) stopReading();
  changed();
}
/* After a reply completed and was read (or could not be read), voice mode listens again. */
const readListeners = new Set<() => void>();
export function onReplyRead(listener: () => void) { readListeners.add(listener); return () => { readListeners.delete(listener); }; }
function replyRead() { readListeners.forEach(listener => listener()); }
function afterAutomatic(auto: boolean) { if (auto && speaking === null && !queue.length && !held) replyRead(); }

function cancelSpeech() {
  automatic = null;
  activeStream = null;
  wakeStream = null;
  startedAt = 0;
  generation++;
  setReadingDucked(false, true);
  stopAudio();
  if (synth && (speaking !== null || synth.speaking || synth.pending)) synth.cancel();
  if (speaking !== null) { speaking = null; changed(); }
}

/* Slice 2: one audio element plays every part, so the tap that unlocked it on a phone serves the replies after it. */
let player: HTMLAudioElement | null = null, fetching: AbortController | null = null;
// A short silent sound that a tap plays to unlock the audio element (iOS plays audio only after a tap).
const SILENCE = 'data:audio/wav;base64,UklGRiwAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQgAAACAgICAgICAgA==';
function audioElement() {
  if (!player && typeof Audio !== 'undefined') player = new Audio();
  return player;
}
function stopAudio() {
  fetching?.abort(); fetching = null;
  if (player) {
    player.onended = player.onerror = null;
    player.pause();
    if (player.src.startsWith('blob:')) URL.revokeObjectURL(player.src);
    player.removeAttribute('src');
  }
}
type SpeechRead = (values: {conversation: string; message: string; part: number; stream?: boolean; voice?: string}, signal?: AbortSignal) =>
  Promise<{audio: Blob; parts: number; final?: boolean}>;

/* The parts of a reply in the provider voice, one after another; the next part is asked for while one plays. */
function playProvider(reply: Reply, auto: boolean, mine: number) {
  const read = (window as any).platformSpeechRead as SpeechRead | undefined, element = audioElement();
  const controller = new AbortController();
  fetching = controller;
  const voiceOverride = providerVoiceOverride();
  if (element && voiceOn && interruptsReading()) void ensureAecOutput(element).catch(() => {});
  const ask = (part: number) => read
    ? read(voiceOverride
      ? {conversation: reply.conversation, message: reply.key, part, voice: voiceOverride}
      : {conversation: reply.conversation, message: reply.key, part}, controller.signal)
    : Promise.reject(new Error('Listen is unavailable. Reload this page.'));
  const finish = (failure?: string) => {
    if (generation !== mine) return;
    if (failure) problem = {key: reply.key, text: failure};
    fetching = null; speaking = null; automatic = null; changed();
    nextReply();
    afterAutomatic(auto);
  };
  const playPart = (part: number, pending: ReturnType<typeof ask>) => {
    pending.then(({audio, parts}) => {
      if (generation !== mine || !element) return;
      const following = part + 1 < parts ? ask(part + 1) : null;
      // The next part is asked for now; a failure of it shows only when its turn comes.
      following?.catch(() => undefined);
      if (element.src.startsWith('blob:')) URL.revokeObjectURL(element.src);
      element.src = URL.createObjectURL(audio);
      element.playbackRate = preferences().rate || 1;
      element.onended = () => { if (generation === mine) { if (following) playPart(part + 1, following); else finish(); } };
      element.onerror = () => finish('The reply could not be played. Try again.');
      const startPlayback = () => {
        if (generation !== mine) return;
        startedAt = Date.now();
        element.play().catch(() => finish('Tap Listen to hear the reply.'));
      };
      if (voiceOn && interruptsReading()) {
        void ensureAecOutput(element).then(startPlayback, startPlayback);
      } else {
        resumeAecOutput(element);
        startPlayback();
      }
    }).catch((error: Error) => { if (generation === mine && error?.name !== 'AbortError') finish(error?.message || 'The reply could not be read aloud. Try again.'); });
  };
  playPart(0, ask(0));
}

/* Stream settled parts of a running reply in the provider voice, prefetching the next part as soon as it settles. */
function playProviderStream(entry: StreamReply, mine: number) {
  const read = (window as any).platformSpeechRead as SpeechRead | undefined, element = audioElement();
  const controller = new AbortController();
  fetching = controller;
  const voiceOverride = providerVoiceOverride();
  if (element && voiceOn && interruptsReading()) void ensureAecOutput(element).catch(() => {});
  const ask = (part: number) => read
    ? read(voiceOverride
      ? {conversation: entry.conversation, message: entry.key, part, stream: true, voice: voiceOverride}
      : {conversation: entry.conversation, message: entry.key, part, stream: true}, controller.signal)
    : Promise.reject(new Error('Listen is unavailable. Reload this page.'));
  let inFlight: {part: number; promise: ReturnType<typeof ask>; streaming: boolean} | null = null;
  let playing = false;
  let retriedFinalPart = -1;
  let serverKnownParts = 0;
  let serverFinalParts: number | null = null;
  const availableCount = () => {
    if (entry.final && !entry.markdown) return 0;
    return serverFinalParts !== null
      ? serverFinalParts
      : Math.max(serverKnownParts, streamParts(entry).length);
  };
  const prefetch = (part: number) => {
    if (inFlight || availableCount() <= part) return;
    const streaming = !entry.final;
    const promise = ask(part);
    // Clear a transient streaming 404 so later updates can re-prefetch; other failures show when this part plays.
    promise.catch((error: Error & {status?: number}) => {
      if (inFlight?.promise === promise && streaming && error?.status === 404) inFlight = null;
    });
    inFlight = {part, promise, streaming};
  };
  const finish = (failure?: string) => {
    if (generation !== mine) return;
    wakeStream = null;
    if (failure || inFlight) {
      inFlight = null;
      controller.abort();
    }
    if (failure) problem = {key: entry.key, text: failure};
    if (entry.final) streams.delete(entry.key);
    else entry.suppressed = true;
    fetching = null; speaking = null; activeStream = null; changed();
    nextReply();
    afterAutomatic(true);
  };
  const advance = () => {
    if (generation !== mine || !element) return;
    if (playing) { prefetch(entry.nextPart + 1); return; }
    if (entry.nextPart >= availableCount()) {
      if (entry.final || serverFinalParts !== null) finish();
      return;
    }
    playing = true;
    const part = entry.nextPart;
    const reused = inFlight && inFlight.part === part ? inFlight : null;
    if (reused) inFlight = null;
    const sentWhileStreaming = reused ? reused.streaming : !entry.final;
    const pending = reused ? reused.promise : ask(part);
    pending.then(({audio, parts, final}) => {
      if (generation !== mine || !element) return;
      if (parts > serverKnownParts) serverKnownParts = parts;
      if (final === true) serverFinalParts = parts;
      if (availableCount() > part + 1) prefetch(part + 1);
      if (element.src.startsWith('blob:')) URL.revokeObjectURL(element.src);
      element.src = URL.createObjectURL(audio);
      element.playbackRate = preferences().rate || 1;
      element.onended = () => {
        if (generation !== mine) return;
        playing = false;
        entry.nextPart = part + 1;
        advance();
      };
      element.onerror = () => finish('The reply could not be played. Try again.');
      const startPlayback = () => {
        if (generation !== mine) return;
        startedAt = Date.now();
        element.play().catch(() => finish('Tap Listen to hear the reply.'));
      };
      if (voiceOn && interruptsReading()) {
        void ensureAecOutput(element).then(startPlayback, startPlayback);
      } else {
        resumeAecOutput(element);
        startPlayback();
      }
    }).catch((error: Error & {status?: number}) => {
      if (generation !== mine || error?.name === 'AbortError') return;
      // While the turn was still running when sent, a 404 means the edge had not observed this part yet;
      // wait for the next update, or retry once if the turn completed while this request was in flight.
      if (sentWhileStreaming && error?.status === 404) {
        playing = false;
        if (entry.final && retriedFinalPart !== part) {
          retriedFinalPart = part;
          advance();
        }
        return;
      }
      finish(error?.message || 'The reply could not be read aloud. Try again.');
    });
  };
  wakeStream = advance;
  advance();
}

/* Stream settled parts of a running reply in a browser voice, speaking each part as soon as it settles. */
function playBrowserStream(entry: StreamReply, mine: number) {
  const voice = chosenVoice();
  if (!synth || !voice) {
    if (entry.final) {
      streams.delete(entry.key);
      speaking = null; activeStream = null; changed();
      nextReply(); afterAutomatic(true);
    }
    return;
  }
  let playing = false;
  const finish = () => {
    if (generation !== mine) return;
    wakeStream = null;
    streams.delete(entry.key);
    speaking = null; activeStream = null; changed();
    nextReply();
    afterAutomatic(true);
  };
  const advance = () => {
    if (generation !== mine || playing) return;
    const parts = streamParts(entry);
    if (entry.nextPart >= parts.length) {
      if (entry.final) finish();
      return;
    }
    playing = true;
    const partIndex = entry.nextPart;
    const utterance = new SpeechSynthesisUtterance(parts[partIndex]);
    utterance.voice = voice; utterance.lang = voice.lang; utterance.rate = preferences().rate || 1;
    startedAt = Date.now();
    utterance.onend = () => {
      if (generation !== mine) return;
      playing = false;
      entry.nextPart = partIndex + 1;
      advance();
    };
    utterance.onerror = (event: SpeechSynthesisErrorEvent) => {
      if (generation !== mine) return;
      const code = event?.error;
      if (code && code !== 'canceled' && code !== 'interrupted') {
        problem = {key: entry.key, text: 'Your browser could not play this voice. Choose another voice in Account › Read aloud, or ask an admin to turn on Company voice.'};
        finish();
        return;
      }
      playing = false;
      entry.nextPart = partIndex + 1;
      advance();
    };
    synth.speak(utterance);
  };
  wakeStream = advance;
  advance();
}

function playStream(entry: StreamReply) {
  cancelSpeech();
  if (problem) { problem = null; changed(); }
  if (provider) {
    const mine = generation;
    speaking = entry.key; activeStream = entry; changed();
    playProviderStream(entry, mine);
    return;
  }
  const voice = chosenVoice();
  if (!synth || !voice) {
    if (entry.final) { streams.delete(entry.key); nextReply(); afterAutomatic(true); }
    return;
  }
  const mine = ++generation;
  speaking = entry.key; activeStream = entry; startedAt = Date.now(); changed();
  playBrowserStream(entry, mine);
}

/* Stop: the reply that is spoken now and every automatic reply that waits. */
export function stopReading(byMember = false, suppressRunning = false) {
  if (suppressRunning) {
    for (const key of running) suppressedRuns.add(key);
  }
  for (const [key, entry] of Array.from(streams.entries())) {
    if (entry.final) streams.delete(key);
    else if (suppressRunning || activeStream === entry || entry.nextPart > 0) entry.suppressed = true;
  }
  queue = [];
  cancelSpeech();
  // The member's Stop reading in voice mode: the microphone listens now, instead of after a reading that ended.
  if (byMember && voiceOn) replyRead();
}

function play(reply: Reply, auto: boolean) {
  cancelSpeech();
  if (problem) { problem = null; changed(); }
  if (provider) {
    if (!speechText(reply.text)) { if (auto) { nextReply(); afterAutomatic(auto); } return; }
    const mine = generation;
    speaking = reply.key; automatic = auto ? reply : null; changed();
    playProvider(reply, auto, mine);
    return;
  }
  const voice = chosenVoice(), parts = speechParts(speechText(reply.text));
  if (!synth || !voice || !parts.length) {
    if (!auto && (!synth || !voice)) {
      problem = {key: reply.key, text: 'This browser has no available voice to read replies aloud. Choose another voice in Account › Read aloud, or ask an admin to turn on Company voice.'};
      changed();
    }
    if (auto) { nextReply(); afterAutomatic(auto); }
    return;
  }
  const mine = ++generation, rate = preferences().rate || 1;
  speaking = reply.key; automatic = auto ? reply : null; startedAt = Date.now(); changed();
  const finishBrowser = (failure?: string) => {
    if (generation !== mine) return;
    if (failure) problem = {key: reply.key, text: failure};
    speaking = null; automatic = null; changed();
    // The end of any reading, the member's Listen too, lets the next automatic reply start.
    nextReply();
    afterAutomatic(auto);
  };
  parts.forEach((part, index) => {
    const utterance = new SpeechSynthesisUtterance(part);
    utterance.voice = voice; utterance.lang = voice.lang; utterance.rate = rate;
    utterance.onerror = (event: SpeechSynthesisErrorEvent) => {
      const code = event?.error;
      if (code && code !== 'canceled' && code !== 'interrupted') {
        synth.cancel();
        finishBrowser('Your browser could not play this voice. Choose another voice in Account › Read aloud, or ask an admin to turn on Company voice.');
        return;
      }
      if (index === parts.length - 1) finishBrowser();
    };
    if (index === parts.length - 1) utterance.onend = () => finishBrowser();
    synth.speak(utterance);
  });
}

/* The member's Listen: this reply now, in place of any automatic reading. */
export function speak(markdown: string, key: string, conversation = '') {
  queue = [];
  if (held) return;
  play({text: markdown, key, conversation}, false);
}

/* Re-read the latest completed reply in the open conversation, for `/voice replay`. */
export function replayLastReply(): boolean {
  if (!readAloudOffered() || !latestReply || !speechText(latestReply.text)) return false;
  primeSpeech();
  speak(latestReply.text, latestReply.key, latestReply.conversation);
  return true;
}

/* While the microphone records, no reply is spoken, so none is recorded into a dictation; the queue waits. */
let held = false;
export function holdReading(on: boolean) {
  if (held === on) return;
  held = on;
  if (on) { const cut = automatic; cancelSpeech(); if (cut) queue.unshift(cut); }
  else nextReply();
}

/* The next automatic reply, when nothing is spoken, the microphone is off and the page is in front (iOS stops speech
 * while it is hidden). */
function nextReply() {
  if (held || speaking !== null || (typeof document !== 'undefined' && document.hidden)) return;
  if (!autoRead()) { queue = []; return; }
  const reply = queue.shift();
  if (reply) { play(reply, true); return; }
  for (const entry of streams.values()) {
    if (entry.suppressed) continue;
    const ready = streamParts(entry).length;
    if (ready > entry.nextPart) { playStream(entry); return; }
    if (entry.final) {
      streams.delete(entry.key);
      if (voiceOn && !queue.length && !held) replyRead();
    }
  }
}

/* A phone speaks only after a tap on the page, also for a reply that arrives later: an empty utterance in the tap
 * lets the next reply be spoken. */
export function primeSpeech() {
  if (provider) {
    // Slice 2: the same rule for the provider voice: a silent sound in the tap unlocks the audio element.
    const element = audioElement();
    if (element && autoRead() && speaking === null) {
      if (voiceOn && interruptsReading()) void ensureAecOutput(element);
      element.src = SILENCE;
      element.play().catch(() => undefined);
    }
    return;
  }
  if (synth && autoRead() && speaking === null && !synth.speaking) synth.speak(new SpeechSynthesisUtterance(''));
}

/* A reply that completed in the open conversation; with Auto-read on, it is spoken after the replies that completed
 * before it. */
export function readCompleted(markdown: string, key: string, conversation = '') {
  if (!autoRead()) { if (voiceOn) replyRead(); return; }
  queue.push({text: markdown, key, conversation});
  nextReply();
}

if (typeof document !== 'undefined') {
  synth?.addEventListener?.('voiceschanged', changed);
  document.addEventListener('visibilitychange', () => {
    // A hidden page cuts the automatic reply, which starts again from its beginning when the page is in front.
    if (document.hidden) { const cut = automatic; cancelSpeech(); if (cut) queue.unshift(cut); return; }
    nextReply();
  });
  window.addEventListener('pagehide', () => stopReading());
}

function useReadAloud() {
  useSyncExternalStore(subscribe, () => version);
  return {offered: readAloudOffered(), speaking, auto: readAloudOffered() && preferences().auto === true, problem};
}

export function useVoiceReadState() {
  useSyncExternalStore(subscribe, () => version);
  return {offered: readAloudOffered(), speaking: speaking !== null, auto: autoRead()};
}

/* "Listen" on an agent reply; while that reply is spoken it is "Stop reading". It makes no request. */
export function ListenButton({text, message, conversation = ''}: {text: string; message: string; conversation?: string}) {
  const {offered, speaking: current, problem: failed} = useReadAloud();
  if (!offered || !speechText(text)) return null;
  const mine = current === message, online = !provider && chosenVoice()?.localService === false;
  return <><button type="button" className="quiet small-button chat-listen" aria-pressed={mine}
    aria-label={online && !mine ? 'Listen with an online voice' : undefined}
    onClick={() => mine ? stopReading(true) : speak(text, message, conversation)}>{mine ? 'Stop reading' : 'Listen'}</button>
    {failed?.key === message && !mine && <small className="muted chat-listen-problem" role="status">{failed.text}</small>}
    {/* An online voice sends the text to the browser vendor; the member sees that at the control that starts it. */}
    {online && <small className="muted chat-listen-online" title="Your browser sends the reply text to the company that makes the browser. Account › Read aloud offers other voices.">
      online voice</small>}</>;
}

/* The fields of a turn that read-aloud uses. */
export type SpokenTurn = {
  message: string; state?: string; outcome?: string; chunks: string[]; set_aside?: number;
  actions?: {type?: string; call_id?: string}[];
};
const RUNNING_STATES = ['queued', 'admitted', 'canceling'];

function hasRunningTool(turn: SpokenTurn): boolean {
  if (turn.outcome !== 'incomplete' || !Array.isArray(turn.actions) || !turn.actions.length) return false;
  const openIds = new Set<string>();
  let openAnon = 0;
  for (const item of turn.actions) {
    if (!item) continue;
    if (item.type === 'tool_call') {
      if (item.call_id) openIds.add(item.call_id);
      else openAnon++;
    } else if (item.type === 'tool_result') {
      if (item.call_id) openIds.delete(item.call_id);
      else openAnon = Math.max(0, openAnon - 1);
    }
  }
  return openIds.size > 0 || openAnon > 0;
}

/* The text that Listen and Auto-read speak: the answer without a draft that the agent set aside, and only for a
 * completed or unverified reply. */
export function replyText(turn: SpokenTurn) {
  if (!['completed', 'unverified'].includes(turn.outcome || '')) return '';
  const aside = turn.set_aside && turn.set_aside < turn.chunks.length ? turn.set_aside : 0;
  return turn.chunks.slice(aside).join('');
}

/* The replies seen running in the open conversation. The chat view gives every update of the whole conversation
 * (followTurns), so a reply whose row the list has not mounted is followed too. */
const running = new Set<string>();
const suppressedRuns = new Set<string>();
const streams = new Map<string, StreamReply>();
let followed = '';
export function forgetRunningReplies() {
  if (activeStream) cancelSpeech();
  running.clear(); suppressedRuns.clear(); streams.clear(); followed = ''; queue = []; latestReply = null;
}

/* Speaks each reply as settled sentences stream in while its conversation is open, and flushes any remaining words
 * when it completes; replies already complete when the conversation opened are not spoken automatically. */
export function followTurns(conversation: string, turns: SpokenTurn[]) {
  if (conversation !== followed) {
    if (activeStream && activeStream.conversation !== conversation) cancelSpeech();
    running.clear(); suppressedRuns.clear(); streams.clear(); queue = []; latestReply = null; followed = conversation;
  }
  let newest: Reply | null = null;
  for (const turn of turns) {
    if (RUNNING_STATES.includes(turn.state || '') && turn.outcome === 'incomplete') {
      running.add(turn.message);
      if (suppressedRuns.has(turn.message) || !autoRead()) continue;
      const aside = turn.set_aside && turn.set_aside <= turn.chunks.length ? turn.set_aside : 0;
      const markdown = turn.chunks.slice(aside).join('');
      const toolRunning = hasRunningTool(turn);
      let entry = streams.get(turn.message);
      if (!entry) {
        entry = {key: turn.message, conversation, markdown, aside, final: false, toolRunning, nextPart: 0, suppressed: false};
        streams.set(turn.message, entry);
      } else {
        if (aside !== entry.aside) {
          if (activeStream === entry) cancelSpeech();
          entry.nextPart = 0;
        }
        entry.markdown = markdown;
        entry.aside = aside;
        entry.toolRunning = toolRunning;
      }
      if (entry.suppressed) continue;
      const ready = streamParts(entry).length;
      if (activeStream === entry) {
        wakeStream?.();
      } else if (ready > entry.nextPart && speaking === null && !held && !(typeof document !== 'undefined' && document.hidden)) {
        playStream(entry);
      }
      continue;
    }
    const completedText = replyText(turn);
    if (completedText && speechText(completedText)) newest = {text: completedText, key: turn.message, conversation};
    if (!running.delete(turn.message)) continue;
    const entry = streams.get(turn.message);
    if (suppressedRuns.delete(turn.message) || entry?.suppressed) {
      streams.delete(turn.message);
      continue;
    }
    if (completedText && autoRead()) {
      const aside = turn.set_aside && turn.set_aside < turn.chunks.length ? turn.set_aside : 0;
      const startedStreaming = !!entry && (entry.nextPart > 0 || activeStream === entry);
      if (startedStreaming && aside === entry.aside) {
        entry.markdown = completedText;
        entry.toolRunning = false;
        entry.final = true;
        if (activeStream === entry) {
          wakeStream?.();
        } else {
          const ready = streamParts(entry).length;
          if (ready > entry.nextPart) nextReply();
          else {
            streams.delete(turn.message);
            if (voiceOn && speaking === null && !queue.length && !held) replyRead();
          }
        }
      } else {
        if (entry && activeStream === entry) cancelSpeech();
        streams.delete(turn.message);
        readCompleted(completedText, turn.message, conversation);
      }
    } else {
      const wasActive = !!entry && activeStream === entry;
      if (entry) {
        entry.markdown = '';
        entry.toolRunning = false;
        entry.final = true;
        if (wasActive) wakeStream?.();
        else streams.delete(turn.message);
      }
      if (!wasActive && voiceOn && speaking === null && !queue.length && !held) replyRead();
    }
  }
  if (newest) latestReply = newest;
}

/* The Account page on its own, for the browser tests of its layout. */
export function mountReadAloudSettings(root: HTMLElement) {
  const view = createRoot(root);
  view.render(<ReadAloudSettings/>);
  return {clear: () => view.unmount()};
}

const langNames = typeof Intl !== 'undefined' && 'DisplayNames' in Intl
  ? new Intl.DisplayNames(['en'], {type: 'language'})
  : null;
function voiceLangLabel(lang: string) {
  if (!lang) return '';
  try { return langNames?.of(lang.split('-')[0]) || ''; } catch { return ''; }
}
function rankVoices(voices: SpeechSynthesisVoice[], query: string): {item: SpeechSynthesisVoice; matched: boolean}[] {
  const q = query.trim().toLowerCase();
  if (!q) return voices.map(item => ({item, matched: true}));
  const score = (item: SpeechSynthesisVoice) => {
    const name = item.name.toLowerCase();
    const lang = item.lang.toLowerCase();
    const langWord = voiceLangLabel(item.lang).toLowerCase();
    if (name.startsWith(q)) return 4;
    if (name.includes(' ' + q) || langWord.startsWith(q)) return 3;
    if (name.includes(q) || langWord.includes(q)) return 2;
    if (lang.includes(q)) return 1;
    return 0;
  };
  return voices
    .map((item, index) => ({item, index, s: score(item)}))
    .sort((a, b) => b.s - a.s || a.index - b.index)
    .map(({item, s}) => ({item, matched: s > 0}));
}

function VoicePicker({voices, selected, onChange}: {
  voices: SpeechSynthesisVoice[];
  selected: SpeechSynthesisVoice | null;
  onChange: (uri: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [hovered, setHovered] = useState<number | null>(null);
  const [previewing, setPreviewing] = useState<string | null>(null);
  const [box, setBox] = useState<{top: number; height: number} | null>(null);
  const [pos, setPos] = useState<{left: number; width: number; top?: number; bottom?: number}>({left: 0, width: 280, top: 0});
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const rowRefs = useRef<(HTMLDivElement | null)[]>([]);

  const q = query.trim().toLowerCase();
  const ranked = rankVoices(voices, query);
  const selectedUri = selected?.voiceURI || '';
  const selectedIdx = ranked.findIndex(entry => entry.item.voiceURI === selectedUri);
  const activeIndex = hovered !== null && hovered < ranked.length
    ? hovered
    : (q ? 0 : (selectedIdx >= 0 ? selectedIdx : 0));

  const stopPreview = () => {
    if (synth) synth.cancel();
    setPreviewing(null);
  };

  const togglePreview = (item: SpeechSynthesisVoice) => {
    if (!synth || typeof SpeechSynthesisUtterance === 'undefined') return;
    if (previewing === item.voiceURI) { stopPreview(); return; }
    synth.cancel();
    const sample = new SpeechSynthesisUtterance(`Hello, this is ${item.name}.`);
    sample.voice = item;
    sample.lang = item.lang;
    sample.rate = preferences().rate || 1;
    sample.onend = () => setPreviewing(cur => (cur === item.voiceURI ? null : cur));
    sample.onerror = () => setPreviewing(cur => (cur === item.voiceURI ? null : cur));
    setPreviewing(item.voiceURI);
    synth.speak(sample);
  };

  useEffect(() => () => { if (synth) synth.cancel(); }, []);

  useLayoutEffect(() => {
    if (!open || !ranked.length) { setBox(null); return; }
    const target = rowRefs.current[activeIndex];
    if (target) setBox({top: target.offsetTop, height: target.offsetHeight});
    else setBox(null);
  }, [open, activeIndex, ranked.length, q]);

  useLayoutEffect(() => {
    if (open && listRef.current) listRef.current.scrollTop = 0;
  }, [open, q]);

  useLayoutEffect(() => {
    if (!open || !triggerRef.current) return;
    const place = () => {
      const rect = triggerRef.current?.getBoundingClientRect();
      if (!rect) return;
      const estimatedH = Math.min(220, voices.length * 42 + 52);
      const fitsBelow = rect.bottom + 6 + estimatedH <= window.innerHeight - 12;
      const width = Math.max(rect.width, 280);
      const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
      setPos({
        left,
        width,
        ...(fitsBelow ? {top: rect.bottom + 6} : {bottom: window.innerHeight - rect.top + 6}),
      });
    };
    place();
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => {
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  }, [open, voices.length]);

  const navRef = useRef({ranked, activeIndex, selectedIdx, onChange});
  navRef.current = {ranked, activeIndex, selectedIdx, onChange};

  useEffect(() => {
    if (!open) { setHovered(null); setQuery(''); stopPreview(); return; }
    const frame = requestAnimationFrame(() => searchRef.current?.focus());
    return () => cancelAnimationFrame(frame);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onPointer = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (triggerRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      const {ranked: list, activeIndex: currentIdx, selectedIdx: selIdx, onChange: commit} = navRef.current;
      if (event.key === 'Escape') { event.preventDefault(); setOpen(false); triggerRef.current?.focus(); }
      else if (event.key === 'ArrowDown' && list.length) { event.preventDefault(); setHovered(prev => ((prev ?? (selIdx >= 0 ? selIdx : -1)) + 1) % list.length); }
      else if (event.key === 'ArrowUp' && list.length) { event.preventDefault(); setHovered(prev => ((prev ?? (selIdx >= 0 ? selIdx : 0)) - 1 + list.length) % list.length); }
      else if (event.key === 'Enter' && !(event.target as Element | null)?.closest('.voice-preview-btn') && list[currentIdx]) {
        event.preventDefault(); commit(list[currentIdx].item.voiceURI); setOpen(false); triggerRef.current?.focus();
      }
    };
    document.addEventListener('pointerdown', onPointer);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('pointerdown', onPointer);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  return <div className="model-select voice-select">
    <button ref={triggerRef} id="read-aloud-voice" type="button"
      className={'model-select-trigger' + (open ? ' is-open' : '')}
      aria-label="Voice" aria-haspopup="listbox" aria-expanded={open}
      onClick={() => setOpen(v => !v)}>
      <svg className="voice-select-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/>
        <path d="M15.54 8.46a5 5 0 0 1 0 7.07"/>
        <path d="M19.07 4.93a10 10 0 0 1 0 14.14"/>
      </svg>
      {selected ? <>
        <span className="model-select-label">
          <span className="model-select-name">{selected.name}</span>
          <span className="model-select-default">{selected.lang}</span>
          {!selected.localService && <span className="model-select-default">online</span>}
        </span>
      </> : <span className="model-select-placeholder">Choose a voice</span>}
      <svg className={'model-select-chev' + (open ? ' is-open' : '')} width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="m6 9 6 6 6-6"/>
      </svg>
    </button>
    {open && typeof document !== 'undefined' && createPortal(
      <div ref={menuRef} className="model-select-menu voice-select-menu" role="listbox" aria-label="Voice"
        style={{left: pos.left, width: pos.width, top: pos.top, bottom: pos.bottom}}>
        {voices.length > 5 && <div className="model-picker-search">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>
          </svg>
          <input ref={searchRef} type="search" value={query} aria-label="Search voices" placeholder="Search voice or language…"
            onChange={e => { setQuery(e.target.value); setHovered(e.target.value.trim() ? 0 : null); }}/>
        </div>}
        <div ref={listRef} className="model-select-list" onMouseLeave={() => setHovered(null)}>
          {box && <div className="model-select-highlight" aria-hidden="true" style={{transform: `translateY(${box.top}px)`, height: box.height}}/>}
          {ranked.map(({item, matched}, idx) => {
            const isCurrent = item.voiceURI === selectedUri;
            const isPlaying = previewing === item.voiceURI;
            const langWord = voiceLangLabel(item.lang);
            return <div key={item.voiceURI} ref={el => { rowRefs.current[idx] = el; }}
              className={'voice-select-row' + (isCurrent ? ' is-selected' : '') + (!matched ? ' is-dimmed' : '')}
              onMouseEnter={() => setHovered(idx)}>
              <button type="button" className={'voice-preview-btn' + (isPlaying ? ' is-playing' : '')}
                aria-label={isPlaying ? `Stop ${item.name} preview` : `Preview ${item.name}`}
                title={isPlaying ? 'Stop preview' : 'Preview voice'}
                onClick={e => { e.stopPropagation(); togglePreview(item); }}>
                {isPlaying ? <span className="voice-eq" aria-hidden="true"><i/><i/><i/></span>
                  : <svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M8 5v14l11-7z"/></svg>}
              </button>
              <button type="button" role="option" aria-selected={isCurrent} className="voice-select-choose"
                onClick={() => { onChange(item.voiceURI); setOpen(false); triggerRef.current?.focus(); }}>
                <span className="model-select-option-body">
                  <span className="model-select-option-top">
                    <span className="model-select-option-name">{item.name}</span>
                    {!item.localService && <span className="model-select-default">online</span>}
                  </span>
                  <span className="model-select-option-meta num">{langWord ? `${langWord} · ${item.lang}` : item.lang}</span>
                </span>
                <span className={'model-select-check' + (isCurrent ? ' on' : '')} aria-hidden="true">
                  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6 9 17l-5-5"/></svg>
                </span>
              </button>
            </div>;
          })}
        </div>
      </div>,
      document.body,
    )}
  </div>;
}

function SpeedSlider({value, onChange}: {value: number; onChange: (rate: number) => void}) {
  const idx = Math.max(0, RATES.indexOf(value as (typeof RATES)[number]));
  const pct = RATES.length > 1 ? (idx / (RATES.length - 1)) * 100 : 0;
  const label = value === 1 ? 'Normal' : `${value}×`;
  return <div className="speed-slider">
    <div className="speed-slider-track-wrap">
      <div className="speed-slider-rail" aria-hidden="true">
        <span className="speed-slider-fill" style={{width: `${pct}%`}}/>
        {RATES.map((rate, i) => (
          <span key={rate} className={'speed-slider-dot' + (i <= idx ? ' is-active' : '')}
            style={{left: `${(i / (RATES.length - 1)) * 100}%`}}/>
        ))}
      </div>
      <input id="read-aloud-rate" className="speed-slider-input" type="range"
        min={0} max={RATES.length - 1} step={1} value={idx}
        aria-label="Speed" aria-valuetext={label}
        onChange={event => onChange(RATES[Number(event.target.value)] ?? 1)}/>
    </div>
    <div className="speed-slider-ticks">
      {RATES.map((rate, i) => (
        <button key={rate} type="button" className={'speed-slider-tick num' + (i === idx ? ' is-current' : '')}
          style={{left: `${(i / (RATES.length - 1)) * 100}%`}}
          onClick={() => onChange(rate)}>
          {rate === 1 ? 'Normal' : `${rate}×`}
        </button>
      ))}
    </div>
  </div>;
}

function VoiceTestButton({voice, rate}: {voice: SpeechSynthesisVoice | null; rate: number}) {
  const [testing, setTesting] = useState(false);
  useEffect(() => () => { if (synth) synth.cancel(); }, []);
  useEffect(() => {
    if (!testing) return;
    if (synth) synth.cancel();
    setTesting(false);
  }, [voice?.voiceURI, rate]);
  const toggle = () => {
    if (!synth || typeof SpeechSynthesisUtterance === 'undefined') return;
    if (testing) { synth.cancel(); setTesting(false); return; }
    synth.cancel();
    const sample = new SpeechSynthesisUtterance(
      voice ? `Hello, this is ${voice.name} speaking at ${rate === 1 ? 'normal' : `${rate} times`} speed.`
        : `Hello, this is your selected voice speaking at ${rate === 1 ? 'normal' : `${rate} times`} speed.`,
    );
    if (voice) { sample.voice = voice; sample.lang = voice.lang; }
    sample.rate = rate;
    sample.onend = () => setTesting(false);
    sample.onerror = () => setTesting(false);
    setTesting(true);
    synth.speak(sample);
  };
  return <button type="button" className="secondary small-button voice-test-btn" aria-pressed={testing} onClick={toggle}>
    {testing ? <><span className="voice-eq" aria-hidden="true"><i/><i/><i/></span> Stop</>
      : <><svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M8 5v14l11-7z"/></svg> Test voice</>}
  </button>;
}

/* The Account page of the member's read-aloud choices on this device. */
export function ReadAloudSettings() {
  const {offered, auto} = useReadAloud();
  const autoBox = <label className="check read-aloud-auto"><input type="checkbox" id="read-aloud-auto" checked={auto}
      onChange={event => setAutoRead(event.target.checked)}/>
      <span>Auto-read replies<small className="muted"> · reads each new reply in the open conversation when it is complete</small></span></label>;
  const rate = readRate();
  const speed = <div className="read-aloud-row read-aloud-speed-row"><span>Speed</span>
      <SpeedSlider value={rate} onChange={next => setReadRate(next)}/></div>;
  // Slice 2: when the company voice offers multiple styles (for example OpenAI), let each member pick their own.
  if (provider) {
    const formatVoice = (name: string) => name ? name[0].toUpperCase() + name.slice(1) : name;
    const selectedStyle = providerVoiceOverride();
    const choices = providerVoiceChoices();
    const defaultStyle = defaultProviderVoice();
    return <section className="account-section read-aloud-settings" aria-label="Read aloud">
      <p className="muted small" id="read-aloud-provider">Your company reads replies with its own voice service. Dezk sends the reply text to that service with your company's key. These choices stay on this device.</p>
      {choices.length > 1 && <div className="read-aloud-row">
        <label htmlFor="read-aloud-provider-voice">Voice style</label>
        <select id="read-aloud-provider-voice" value={selectedStyle}
          onChange={event => setProviderVoiceChoice(event.target.value)}>
          <option value="">{defaultStyle ? `Company default (${formatVoice(defaultStyle)})` : 'Company default'}</option>
          {choices.map(item => <option key={item} value={item}>{formatVoice(item)}</option>)}
        </select>
      </div>}
      {speed}{autoBox}</section>;
  }
  if (!synth) return <p className="muted">This browser cannot read replies aloud.</p>;
  if (!offered) return <p className="muted">{policy === 'local_only'
    ? 'Your company allows only voices that speak on this device, and this device has none. Your device settings can add a voice.'
    : 'This browser has no voice to read replies aloud.'}</p>;
  const voices = listedVoices(offeredVoices()), voice = chosenVoice();
  return <section className="account-section read-aloud-settings" aria-label="Read aloud">
    <p className="muted small">Your browser reads replies with its own voice. These choices stay on this device.</p>
    <div className="read-aloud-row"><span>Voice</span>
      <VoicePicker voices={voices} selected={voice} onChange={uri => savePreferences({voice: uri})}/></div>
    {voice && !voice.localService && <p className="muted small" id="read-aloud-online">This is an online voice: your browser sends the reply text to the company that makes the browser. Choose a voice without “online” to keep the text on this device.</p>}
    {speed}
    <div className="read-aloud-row"><span></span><VoiceTestButton voice={voice} rate={rate}/></div>
    {autoBox}
  </section>;
}
