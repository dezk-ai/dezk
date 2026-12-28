/* Markdown answer renderer with streaming reveal, citation markup, and diagram drawing.
 * Kept in its own module so room-share.tsx can preview an answer without importing turn.tsx. */
import {memo, useEffect, useLayoutEffect, useRef} from 'react';
import {FENCE_OPEN, fenceCloses, markdown} from './markdown';
import {drawDiagrams} from './markdown-document';
import {citationMarkup, type CitationDetails} from './citation-evidence';

// The stream sends a running answer about twice a second. New words appear
// over this interval instead of in one jump; nothing waits on it.
export const REVEAL_MS = 450;
const LIVE_FRAME_MIN_MS = 32;
const reducedMotion = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches;
const wordEnd = (text: string, from: number) => {
  const space = text.slice(from).search(/\s/);
  return space < 0 ? text.length : from + space;
};

const NO_SOURCES: string[] = [];
// A whole reply that arrives at once is revealed at about 330 characters a second, between these bounds.
const WHOLE_REVEAL_MS_PER_CHAR = 3, WHOLE_REVEAL_MAX_MS = 2500;
// The forms that the host recognizes too (workspaces/model_follow_through.py).
const TEXT_TOOL_CALL = /(?:^|\n)[ \t]*(?:<tool_call>\s*(?:<function|\{)|<(?:[\w-]+:)?function_calls>\s*<(?:[\w-]+:)?invoke\b|<(?:[\w-]+:)?invoke name="[^"\n]+">)[\s\S]*$/i;
// A member who names one of these tags asks about such text, so the answer shows it in full.
const TOOL_CALL_TAG = /<tool_call>|<function[ =]|<(?:[\w-]+:)?(?:function_calls>|invoke name="[^"\n]+">)/i;

/** Split streaming markdown at the last blank line outside open fences and tables so
 * earlier blocks keep their DOM nodes while only the trailing block re-parses. */
function splitSettledBlocks(raw: string): [string, string] {
  let fenceMark = '';
  let hasContent = false;
  let lastBreak = 0;
  let pos = 0;
  while (pos < raw.length) {
    const nl = raw.indexOf('\n', pos);
    const lineEnd = nl < 0 ? raw.length : nl + 1;
    const line = nl < 0 ? raw.slice(pos) : raw.slice(pos, nl);
    if (fenceMark) {
      if (fenceCloses(line, fenceMark)) fenceMark = '';
      hasContent = true;
    } else {
      const open = FENCE_OPEN.exec(line);
      if (open) {
        fenceMark = open[2];
        hasContent = true;
      } else {
        const trimmed = line.trim();
        if (!trimmed) {
          if (hasContent && nl >= 0) lastBreak = lineEnd;
        } else {
          hasContent = true;
        }
      }
    }
    pos = lineEnd;
  }
  return lastBreak > 0 ? [raw.slice(0, lastBreak), raw.slice(lastBreak)] : ['', raw];
}

function plainParagraphNodes(text: string): DocumentFragment {
  const fragment = document.createDocumentFragment();
  let paragraph: HTMLParagraphElement | null = null;
  for (const raw of text.split('\n')) {
    const line = raw.trim();
    if (!line) { paragraph = null; continue; }
    if (!paragraph) { paragraph = document.createElement('p'); fragment.append(paragraph); }
    else paragraph.append(document.createElement('br'));
    paragraph.append(line);
  }
  return fragment;
}

/** `reveal`: the built-in assistants get each reply whole, not streamed; a reply that arrived
 * while the page was open types out from its start, so it does not appear all at once. `onPaint`
 * runs after each revealed step, for a page that keeps the newest text in view. */
/** The answer without a tool call that the model wrote as text: that call ran nothing, so the answer stops before it. */
export const withoutWrittenCall = (text: string, asked = '') => TOOL_CALL_TAG.test(asked) ? text : text.replace(TEXT_TOOL_CALL, '');

export const Answer = memo(function Answer({text, unverified, live = false, evidence, sources = NO_SOURCES, message = '', offset = 0, reveal = false, asked = '', onPaint}: {text: string; unverified: boolean; live?: boolean; evidence?: CitationDetails; sources?: string[]; message?: string; offset?: number; reveal?: boolean; asked?: string; onPaint?: () => void}) {
  const ref = useRef<HTMLDivElement>(null);
  // Text already on the page when it mounts is shown at once; only what a
  // live turn adds afterwards is revealed, and the rest of it after the turn ends.
  const shown = useRef<string | null>(reveal ? '' : null), revealing = useRef(live || reveal), whole = useRef(reveal);
  // Mermaid diagrams draw only in a complete answer, so a half-written one never shows an error.
  const undraw = useRef<() => void>(() => {});
  const settledCache = useRef<{text: string; count: number; rich: boolean}>({text: '', count: 0, rich: false});
  useEffect(() => () => undraw.current(), []);
  useLayoutEffect(() => {
    if (live) revealing.current = true;
    const resetSettled = () => { settledCache.current = {text: '', count: 0, rich: false}; };
    const paint = (value: string) => {
      const container = ref.current!;
      const clean = withoutWrittenCall(value, asked);
      if (live && !evidence?.references?.length) {
        const [settled, tail] = splitSettledBlocks(clean);
        if (settled) {
          let {text: cachedSettled, count: settledCount, rich: settledRich} = settledCache.current;
          const tailRich = tail ? markdown(tail) : null;
          if (settled !== cachedSettled) {
            const parsedSettled = markdown(settled);
            settledRich = !!parsedSettled || !!tailRich;
            const settledNode = parsedSettled || (tailRich ? plainParagraphNodes(settled) : document.createTextNode(settled.replace(/^\s*\n|\n\s*$/g, '')));
            container.replaceChildren(settledNode);
            settledCount = container.childNodes.length;
            settledCache.current = {text: settled, count: settledCount, rich: settledRich};
          } else {
            // Re-render plain prefix as <p> nodes if markdown syntax just appeared in tail.
            if (!settledRich && tailRich && settledCount === 1 && container.firstChild?.nodeType === Node.TEXT_NODE) {
              container.replaceChildren(plainParagraphNodes(settled));
              settledCount = container.childNodes.length;
              settledCache.current = {text: settled, count: settledCount, rich: true};
              settledRich = true;
            }
            while (container.childNodes.length > settledCount) container.lastChild!.remove();
          }
          const anyRich = settledRich || !!tailRich;
          container.classList.toggle('md', anyRich);
          if (tail) {
            const sep = anyRich ? '' : (settled.match(/\n\s*$/)?.[0] ?? '');
            container.append(tailRich || (anyRich ? plainParagraphNodes(tail) : document.createTextNode(sep + tail.replace(/\n\s*$/g, ''))));
          }
          shown.current = value;
          undraw.current();
          undraw.current = () => {};
          return;
        }
      }
      resetSettled();
      const formatted = citationMarkup(clean, evidence, sources, message, offset);
      const rich = markdown(formatted.text, formatted.links);
      const previous = live ? [] : [...container.querySelectorAll<HTMLElement>('.md-diagram')];
      container.classList.toggle('md', !!rich);
      // Plain text keeps its line breaks, so the blank lines that followed an earlier draft are not shown.
      container.replaceChildren(rich || document.createTextNode(formatted.text.replace(/^\s*\n|\n\s*$/g, '')));
      shown.current = value;
      undraw.current();
      undraw.current = !live && value === text ? drawDiagrams(container, previous) : () => {};
    };
    const from = shown.current;
    if (from === null || !revealing.current || reducedMotion() || !text.startsWith(from) || text.length <= from.length) {
      paint(text);
      return;
    }
    const duration = whole.current ? Math.min(WHOLE_REVEAL_MAX_MS, Math.max(REVEAL_MS, text.length * WHOLE_REVEAL_MS_PER_CHAR)) : REVEAL_MS;
    whole.current = false;
    let frame = 0, painted = from.length, began = -1, lastPaint = -1;
    const complete = () => { if (painted < text.length) { paint(text); painted = text.length; onPaint?.(); } };
    // A browser runs no frame in a background tab, so the answer stayed blank there.
    let finish = setTimeout(complete, duration + 100);
    const step = (now: number) => {
      // The reveal starts at its first frame: on a busy page that frame can come after the whole duration.
      if (began < 0) { began = now; clearTimeout(finish); finish = setTimeout(complete, duration + 100); }
      const fraction = Math.min(1, (now - began) / duration);
      const cut = fraction >= 1 ? text.length : wordEnd(text, from.length + Math.floor((text.length - from.length) * fraction));
      if (cut > painted && (cut >= text.length || lastPaint < 0 || now - lastPaint >= LIVE_FRAME_MIN_MS)) {
        paint(text.slice(0, cut));
        painted = cut;
        lastPaint = now;
        onPaint?.();
      }
      if (cut < text.length) frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => { cancelAnimationFrame(frame); clearTimeout(finish); };
  }, [text, asked, unverified, live, evidence, sources, message, offset]);
  return <div ref={ref} className={'chat-answer' + (unverified ? ' unverified' : '')}/>;
});
