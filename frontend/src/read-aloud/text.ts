/* Pure markdown-to-speech text sanitization, sentence chunking, and turn text helpers. */
import {FENCE_OPEN, fenceCloses} from '../markdown';

// Some browsers stop a long utterance, so the text is spoken in sentence parts of about this many characters.
export const PART_CHARS = 200;
// Streaming read-aloud: start Part 0 quickly on the first short sentence or clause, then batch later parts.
export const STREAM_PART_CHARS = 240, STREAM_MIN_WORDS = 8, STREAM_MIN_CHARS = 40;
export const STREAM_FIRST_PART_CHARS = 120, STREAM_FIRST_MIN_WORDS = 3, STREAM_FIRST_MIN_CHARS = 15;
export const STREAM_FIRST_CLAUSE_WORDS = 6, STREAM_FIRST_CLAUSE_CHARS = 32;

export type Reply = {text: string; key: string; conversation: string};

export type StreamReply = {
  key: string; conversation: string; markdown: string; aside: number; final: boolean; toolRunning: boolean;
  nextPart: number; suppressed: boolean;
  cachedMarkdown?: string; cachedFinal?: boolean; cachedToolRunning?: boolean; cachedParts?: string[];
};

/* The fields of a turn that read-aloud uses. */
export type SpokenTurn = {
  message: string; state?: string; outcome?: string; chunks: string[]; set_aside?: number; silent?: boolean;
  actions?: {type?: string; call_id?: string}[];
  steering?: {sequence: number; text: string; spoken?: boolean}[];
};

export function streamParts(entry: StreamReply): string[] {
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

const SILENT_IGNORE_RE = /^\s*(?:\[\s*(?:no_response|ignore)\s*\]|`?no_response`?)[.!]*\s*$/i;

export function isSilentIgnoreReply(markdown: string): boolean {
  return Boolean(markdown) && SILENT_IGNORE_RE.test(markdown);
}

/* The speech text of a reply's markdown, after the rules of the Hermes desktop app (sanitizeTextForSpeech).
 * Code blocks, URLs, file paths, identifiers, hashes and emoji are silent; a link reads as its text; a table reads as
 * its header cells; a colon at the end of a line becomes a stop. Silence, not an English placeholder word, keeps the
 * speech right for a voice in another language. */
function speechTextWithTrailingSpace(markdown: string): {text: string; trailingSpace: boolean} {
  if (isSilentIgnoreReply(markdown)) return {text: '', trailingSpace: false};
  const sanitized = withoutCode(markdown)
    .replace(/^\|.*\|[ \t]*$(?:\n^\|.*\|[ \t]*$)*/gm, block => {
      const head = block.split('\n')[0].split('|').map(cell => cell.trim()).filter(Boolean);
      return '\n' + head.join(', ') + '.\n';
    })
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/`([^`\n]+)`/g, (_, code: string) => /[/\\._:=()<>{}\[\]]|\d{3,}/.test(code) ? ' ' : code)
    .replace(/\b(?:https?|ftp|file):\/\/\S+|\bwww\.\S+/gi, ' ')
    .replace(/\b(?:(?:[a-z0-9-]+\.)+(?:com|org|net|io|ai|dev|app|gov|edu|co|digital|cloud|xyz|me|gg|tv|info|biz|us|uk|ca|de|fr|au|jp)|[a-z0-9-]+(?:\.[a-z0-9-]+){2,})(?::\d+)?\/(?:[^\s.,!?;:)\]]|[.,!?;:](?=\S))*/gi, ' ')
    .replace(/(?:^|\s)(?:~|\.{1,2})?\/[\w.-]+(?:\/[\w.-]+)+/g, ' ')
    .replace(/\b[\w-]+(?:\/[\w.-]+)+\.\w{1,5}\b/g, ' ')
    .replace(/\barn:aws[a-z-]*:[^\s.,;)]+/gi, ' ')
    .replace(/\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi, ' ')
    .replace(/\b(?:sha(?:1|256|384|512)|md5):[0-9a-f]{6,}\b/gi, ' ')
    .replace(/\b0x[0-9a-f]{4,}\b/gi, ' ')
    .replace(/\b[a-z]{1,6}-(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{8,}\b/gi, ' ')
    .replace(/\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,}\b/gi, ' ')
    .replace(/\b(?=[a-z0-9_]*[a-z])(?=[a-z0-9_]*\d)[a-z0-9_]{16,}\b/gi, ' ')
    .replace(/\b\d{9,}\b/g, ' ')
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

export function hasRunningTool(turn: SpokenTurn): boolean {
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
  if (turn.silent || !['completed', 'unverified'].includes(turn.outcome || '')) return '';
  const aside = turn.set_aside && turn.set_aside < turn.chunks.length ? turn.set_aside : 0;
  return turn.chunks.slice(aside).join('');
}
