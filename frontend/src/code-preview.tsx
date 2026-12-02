/* A read-only source-code preview with line numbers, highlighting, a wrap toggle and
 * a copy control, wherever a text file previews (chat files, file panes, the Files viewer).
 * The text is untrusted. The page shows it at once as plain text, and highlights it in a worker
 * (code-worker.ts) with a time limit. React writes every piece as text inside a span whose class
 * comes from a fixed list; nothing from the file is parsed as markup or run. Line numbers are CSS
 * content, so a selection and the Copy control hold only the file's text. These are application
 * guards in the page; the worker is the browser's control. */
import {useEffect, useLayoutEffect, useMemo, useState} from 'react';
import {chatAsset} from './markdown-document';
import {checkedParts, HIGHLIGHT_TIME_LIMIT, LINE_LIMIT, LONG_LINE, languageOfFence, ROLES, WORKER_LOAD_LIMIT, type Language, type Part} from './code-languages';

declare const __CODE_WORKER__: string;

type Highlight = {state: 'plain' | 'pending' | 'done' | 'large' | 'late' | 'stopped' | 'crashed' | 'unavailable'; parts: Part[] | null};
/* 'late' is a job past its time, and 'crashed' a worker that failed on a job after it loaded. Either
 * can come from the page or the browser rather than the text (a busy page, low memory), so
 * neither is kept the first time: the preview offers Try again, and a later preview tries again.
 * Each kind counts on its own, and a new worker answer clears both counts. The second time of
 * one kind for the same text, the page keeps it as 'large' or 'stopped'. 'unavailable' is a worker
 * that did not load; it is never kept. */
type Result = Part[] | 'large' | 'failed' | 'stopped' | 'late' | 'crashed' | 'unavailable';

// The last few answers, so a tab or pane that shows a file again does not highlight it again.
const answers = new Map<string, Part[] | 'large' | 'failed' | 'stopped'>();
const strikes = new Map<string, number>();
function remember(key: string, value: Result): Result {
  if (value === 'unavailable') return value;
  if (value === 'late' || value === 'crashed') {
    // Each kind counts on its own; a new worker answer clears both.
    const strike = value + '\0' + key, count = (strikes.get(strike) || 0) + 1;
    strikes.delete(strike); strikes.set(strike, count);
    while (strikes.size > 32) strikes.delete(strikes.keys().next().value!);
    if (count < 2) return value;
    value = value === 'late' ? 'large' : 'stopped';
  } else {
    strikes.delete('late\0' + key); strikes.delete('crashed\0' + key);
  }
  answers.delete(key); answers.set(key, value);
  while (answers.size > 8) answers.delete(answers.keys().next().value!);
  return value;
}

/* One shared worker highlights one text at a time, so the page never runs more than one
 * highlighter however many previews are open. Previews of the same text share one job. The
 * running job keeps its answer for later previews even when its own previews have closed; a
 * queued job whose previews have all closed is dropped. A job has HIGHLIGHT_TIME_LIMIT from when
 * the loaded worker receives it; a late job ends its worker. A worker that does not load within
 * WORKER_LOAD_LIMIT ends, and every waiting preview shows plain text with a note. A worker that
 * fails after it loaded ends only its running job, and the next job starts a new worker. */
type Job = {key: string; text: string; language: string; waiters: Set<(value: Result) => void>};
const queue: Job[] = [];
let worker: Worker | null = null, ready = false, running: Job | null = null, timer = 0;

function stopWorker() { clearTimeout(timer); worker?.terminate(); worker = null; ready = false; }

function deliver(job: Job, value: Result) {
  value = remember(job.key, value);
  for (const waiter of job.waiters) waiter(value);
  job.waiters.clear();
}

function finish(value: Result, drain = false) {
  const job = running;
  clearTimeout(timer); running = null;
  if (job) deliver(job, value);
  if (drain) while (queue.length) deliver(queue.shift()!, value);
  next();
}

function send() {
  if (!worker || !ready || !running) return;
  clearTimeout(timer);
  timer = window.setTimeout(() => { stopWorker(); finish('late'); }, HIGHLIGHT_TIME_LIMIT);
  worker.postMessage({text: running.text, language: running.language});
}

function failed() {
  // Before the worker loads, nothing can be highlighted now; after, only the running job is lost.
  const loading = !ready;
  stopWorker(); finish(loading ? 'unavailable' : 'crashed', loading);
}

function next() {
  if (running) return;
  let job: Job | undefined;
  // A job is unique for its text, and a preview starts one only when no answer is kept.
  while ((job = queue.shift()) && !job.waiters.size);
  if (!job) return;
  running = job;
  if (worker) { send(); return; }
  try {
    worker = new Worker(chatAsset(__CODE_WORKER__), {type: 'module', name: 'code-preview'});
    timer = window.setTimeout(failed, WORKER_LOAD_LIMIT);
    worker.onmessage = event => {
      const answer = event.data;
      if (answer && answer.ready === true) { ready = true; send(); return; }
      if (!running) return;
      finish(answer && answer.ok === false && answer.reason === 'large' ? 'large' : checkedParts(answer, running.text) || 'failed');
    };
    worker.onerror = event => { event.preventDefault(); failed(); };
    worker.onmessageerror = failed;
  } catch (_) {
    stopWorker(); finish('unavailable', true);
  }
}

function highlightIn(key: string, text: string, language: string, done: (value: Result) => void): () => void {
  let job = running && running.key === key ? running : queue.find(item => item.key === key);
  if (!job) { job = {key, text, language, waiters: new Set()}; queue.push(job); }
  job.waiters.add(done);
  next();
  const mine = job;
  return () => { mine.waiters.delete(done); };
}

const longLine = (text: string) => {
  for (let start = 0; start < text.length;) {
    const end = text.indexOf('\n', start);
    if ((end < 0 ? text.length : end) - start > LONG_LINE) return true;
    if (end < 0) break;
    start = end + 1;
  }
  return false;
};

const stateOf = (result: Result | undefined): Highlight => Array.isArray(result) ? {state: 'done', parts: result}
  : result === 'large' || result === 'late' || result === 'stopped' || result === 'crashed' || result === 'unavailable' ? {state: result, parts: null}
  : result === undefined ? {state: 'pending', parts: null} : {state: 'plain', parts: null};

/* Try again runs its own file again. When its highlighter could not start, which is about the
 * worker and not the text, it also runs every other preview whose highlighter could not start.
 * Other previews do not change. A preview listens only while it shows a retry note. */
const retryListeners = new Set<(clicked: string, unavailable: boolean) => void>();
function retry(key: string, unavailable: boolean) { for (const listener of retryListeners) listener(key, unavailable); }
const RETRYABLE = new Set<Highlight['state']>(['late', 'crashed', 'unavailable']);

function useHighlight(text: string, language: Language | null): Highlight & {key: string} {
  // The key and the line check are worked out once for each text, not on each render.
  const {key, long} = useMemo(() => ({key: language && text ? language.id + '\0' + text : '', long: !!language && longLine(text)}), [text, language?.id]);
  const initial = (): Highlight => !key ? {state: 'plain', parts: null} : long ? {state: 'large', parts: null} : stateOf(answers.get(key));
  const [value, setValue] = useState<Highlight & {key: string}>(() => ({...initial(), key}));
  const [run, setRun] = useState(0);
  // A layout effect, so the listener is in place before the Try again button can be clicked.
  useLayoutEffect(() => {
    if (value.key !== key || !RETRYABLE.has(value.state)) return;
    const state = value.state;
    const listener = (clicked: string, unavailable: boolean) => {
      if (clicked === key || unavailable && state === 'unavailable') setRun(n => n + 1);
    };
    retryListeners.add(listener);
    return () => { retryListeners.delete(listener); };
  }, [value, key]);
  useEffect(() => {
    const now = initial();
    setValue({...now, key});
    if (now.state !== 'pending') return;
    return highlightIn(key, text, language!.id, result => setValue({...stateOf(result), key}));
  }, [key, run]);
  // Until the effect runs for new text, show the new text plainly rather than the old tokens.
  return value.key === key ? value : {state: 'pending', parts: null, key};
}

/** The pieces of each line. A line's ending (LF or CRLF) is not drawn; the last empty line after
 * a final line break is not a line. */
function splitLines(parts: Part[]): Part[][] {
  const lines: Part[][] = [[]];
  for (const [role, text] of parts) {
    const pieces = text.split('\n');
    pieces.forEach((piece, i) => {
      if (i > 0) lines.push([]);
      if (piece) lines[lines.length - 1].push([role, piece]);
    });
  }
  for (let i = 0; i < lines.length - 1; i++) {
    const line = lines[i], last = line[line.length - 1];
    if (last && last[1].endsWith('\r')) {
      if (last[1].length === 1) line.pop(); else line[line.length - 1] = [last[0], last[1].slice(0, -1)];
    }
  }
  if (lines.length > 1 && !lines[lines.length - 1].length) lines.pop();
  return lines;
}

/** The text up to the line limit, and the text's line count. */
function shownText(text: string): {shown: string; total: number} {
  let at = -1, count = 0;
  while (count < LINE_LIMIT) {
    const end = text.indexOf('\n', at + 1);
    if (end < 0) return {shown: text, total: count + (text.length > at + 1 ? 1 : 0)};
    at = end;
    count++;
  }
  if (at === text.length - 1) return {shown: text, total: count};
  let total = text.endsWith('\n') ? 0 : 1;
  for (let i = 0; i < text.length; i++) if (text.charCodeAt(i) === 10) total++;
  return {shown: text.slice(0, at + 1), total};
}

const WRAP_KEY = 'code-preview-wrap';
const savedWrap = () => { try { return localStorage.getItem(WRAP_KEY) === '1'; } catch (_) { return false; } };

export function CodeView({text, language, title, copyText, formatted = false, marked}: {text: string; language: Language | null;
  title: string; copyText?: string; formatted?: boolean; marked?: number[]}) {
  const {shown, total} = useMemo(() => shownText(text), [text]);
  const highlight = useHighlight(shown, language);
  const lines = useMemo(() => splitLines(highlight.parts || [[0, shown]]), [highlight.parts, shown]);
  const changed = useMemo(() => new Set(marked || []), [marked]);
  const [wrap, setWrap] = useState(savedWrap);
  const [copied, setCopied] = useState('');
  const limited = shown !== text;
  useEffect(() => {
    if (!copied) return;
    const clear = setTimeout(() => setCopied(''), 2000);
    return () => clearTimeout(clear);
  }, [copied]);
  const toggleWrap = () => {
    setWrap(!wrap);
    try { localStorage.setItem(WRAP_KEY, wrap ? '0' : '1'); } catch (_) { /* a per-viewer convenience only */ }
  };
  // Copy gives the file's own text (all of a formatted file, the lines shown of another), without line numbers.
  const copy = async () => {
    try { await navigator.clipboard.writeText(copyText !== undefined ? copyText : shown); setCopied('Copied'); }
    catch (_) { setCopied('Copy failed'); }
  };
  const label = language?.label || 'Plain text';
  const digits = Math.max(2, String(lines.length).length);
  return <div className="code-view">
    <div className="code-tools">
      <span className="code-lang num">{label}{formatted ? ' · formatted' : ''} · {total.toLocaleString('en-US')} {total === 1 ? 'line' : 'lines'}</span>
      <button type="button" className="quiet small-button" aria-pressed={wrap} onClick={toggleWrap}>Wrap lines</button>
      <button type="button" className="secondary small-button" onClick={() => void copy()} aria-label={`Copy the text of ${title}`}>Copy</button>
      <span className="code-copied muted small" role="status" aria-live="polite">{copied}</span>
    </div>
    {!text ? <p className="muted file-preview-note">This file is empty.</p>
      : <pre className={`code-body code-digits-${digits}` + (wrap ? ' code-wrap' : '')} tabIndex={0} aria-label={`${title}, ${label} source`}
        aria-busy={highlight.state === 'pending'} data-highlight={highlight.state}><code>{lines.map((line, i) =>
          <span key={i} className={'code-line' + (changed.has(i) ? ' files-line-changed' : '')} data-line={i + 1}><span className="code-text">{line.map(([role, piece], j) =>
            role ? <span key={j} className={'tok-' + ROLES[role]}>{piece}</span> : piece)}</span></span>)}</code></pre>}
    {limited && <p className="muted file-preview-note">Showing the first {lines.length.toLocaleString('en-US')} of {total.toLocaleString('en-US')} lines. Download the file for the rest.</p>}
    {highlight.state === 'large' && <p className="muted file-preview-note">Shown without colours: the file is too large, or its lines too long, to highlight quickly.</p>}
    {RETRYABLE.has(highlight.state) && <p className="muted file-preview-note">
      Shown without colours: {highlight.state === 'late' ? 'highlighting took too long.' : highlight.state === 'crashed' ? 'the highlighter stopped.'
        : 'the highlighter could not start.'} <button type="button" className="quiet small-button" onClick={() => retry(highlight.key, highlight.state === 'unavailable')}
          aria-label={`Try again to highlight ${title}`}>Try again</button></p>}
    {highlight.state === 'stopped' && <p className="muted file-preview-note">Shown without colours: the highlighter stopped on this file.</p>}
  </div>;
}

/* Owner, 2026-11-16: a Markdown document's code blocks. Each fenced block with a known language
 * goes through the same worker and limits as a code file; its tokens are text in spans whose class comes
 * from the fixed role list. A block that cannot be highlighted stays plain. Each block gets a Copy button
 * that copies the block's text. Returns the cleanup that stops waiting for the worker. */
export function decorateCode(root: HTMLElement): () => void {
  const stops: (() => void)[] = [];
  for (const code of root.querySelectorAll<HTMLElement>('pre > code')) {
    const pre = code.parentElement!;
    if (pre.closest('.md-diagram') || pre.parentElement?.classList.contains('md-code')) continue;
    const box = document.createElement('div');
    box.className = 'md-code';
    pre.replaceWith(box);
    box.appendChild(pre);
    const text = code.textContent || '';
    const language = languageOfFence(code.dataset.language || '');
    const copy = document.createElement('button');
    copy.type = 'button'; copy.className = 'md-copy secondary small-button'; copy.textContent = 'Copy';
    copy.setAttribute('aria-label', language ? `Copy the ${language.label} code` : 'Copy the code');
    copy.addEventListener('click', () => {
      navigator.clipboard.writeText(text).then(() => { copy.textContent = 'Copied'; }, () => { copy.textContent = 'Copy failed'; });
      window.setTimeout(() => { copy.textContent = 'Copy'; }, 1500);
    });
    box.appendChild(copy);
    if (!language || !text.trim() || text.length > CHAR_LIMIT_FOR_BLOCK || longLine(text)) continue;
    code.dataset.highlight = 'pending';
    stops.push(highlightIn('md\0' + language.id + '\0' + text, text, language.id, result => {
      if (!Array.isArray(result)) { code.dataset.highlight = 'plain'; return; }
      const parts = document.createDocumentFragment();
      for (const [role, piece] of result) {
        if (!role) { parts.appendChild(document.createTextNode(piece)); continue; }
        const span = document.createElement('span');
        span.className = 'tok-' + ROLES[role];
        span.textContent = piece;
        parts.appendChild(span);
      }
      // The tokens must spell the block's text exactly; otherwise it stays plain.
      if (result.map(part => part[1]).join('') !== text) { code.dataset.highlight = 'plain'; return; }
      code.replaceChildren(parts);
      code.dataset.highlight = 'done';
    }));
  }
  return () => { for (const stop of stops) stop(); };
}
const CHAR_LIMIT_FOR_BLOCK = 200_000;
