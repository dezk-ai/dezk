/* Markdown answer renderer with streaming reveal, citation markup, and diagram drawing.
 * Kept in its own module so room-share.tsx can preview an answer without importing turn.tsx. */
import {useEffect, useLayoutEffect, useRef} from 'react';
import {markdown} from './markdown';
import {drawDiagrams} from './markdown-document';
import {citationMarkup, type CitationDetails} from './citation-evidence';

// The stream sends a running answer about twice a second. New words appear
// over this interval instead of in one jump; nothing waits on it.
export const REVEAL_MS = 450;
const reducedMotion = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches;
const wordEnd = (text: string, from: number) => {
  const space = text.slice(from).search(/\s/);
  return space < 0 ? text.length : from + space;
};

const NO_SOURCES: string[] = [];
// A whole reply that arrives at once is revealed at about 330 characters a second, between these bounds.
const WHOLE_REVEAL_MS_PER_CHAR = 3, WHOLE_REVEAL_MAX_MS = 2500;
const TEXT_TOOL_CALL = /(?:^|\n)[ \t]*<tool_call>\s*(?:<function|\{)[\s\S]*$/;

/** `reveal`: the built-in assistants get each reply whole, not streamed; a reply that arrived
 * while the page was open types out from its start, so it does not appear all at once. `onPaint`
 * runs after each revealed step, for a page that keeps the newest text in view. */
export function Answer({text, unverified, live = false, evidence, sources = NO_SOURCES, message = '', offset = 0, reveal = false, onPaint}: {text: string; unverified: boolean; live?: boolean; evidence?: CitationDetails; sources?: string[]; message?: string; offset?: number; reveal?: boolean; onPaint?: () => void}) {
  const ref = useRef<HTMLDivElement>(null);
  // Text already on the page when it mounts is shown at once; only what a
  // live turn adds afterwards is revealed, and the rest of it after the turn ends.
  const shown = useRef<string | null>(reveal ? '' : null), revealing = useRef(live || reveal), whole = useRef(reveal);
  // Mermaid diagrams draw only in a complete answer, so a half-written one never shows an error.
  const undraw = useRef<() => void>(() => {});
  useEffect(() => () => undraw.current(), []);
  useLayoutEffect(() => {
    if (live) revealing.current = true;
    const paint = (value: string) => {
      // A tool call the model wrote as text ran nothing; the answer stops before it.
      const formatted = citationMarkup(value.replace(TEXT_TOOL_CALL, ''), evidence, sources, message, offset);
      const rich = markdown(formatted.text, formatted.links);
      const previous = [...ref.current!.querySelectorAll<HTMLElement>('.md-diagram')];
      ref.current!.classList.toggle('md', !!rich);
      // Plain text keeps its line breaks, so the blank lines that followed an earlier draft are not shown.
      ref.current!.replaceChildren(rich || document.createTextNode(formatted.text.replace(/^\s*\n|\n\s*$/g, '')));
      shown.current = value;
      undraw.current();
      undraw.current = !live && value === text ? drawDiagrams(ref.current!, previous) : () => {};
    };
    const from = shown.current;
    if (from === null || !revealing.current || reducedMotion() || !text.startsWith(from) || text.length <= from.length) {
      paint(text);
      return;
    }
    const duration = whole.current ? Math.min(WHOLE_REVEAL_MAX_MS, Math.max(REVEAL_MS, text.length * WHOLE_REVEAL_MS_PER_CHAR)) : REVEAL_MS;
    whole.current = false;
    let frame = 0, painted = from.length, began = -1;
    const complete = () => { if (painted < text.length) { paint(text); painted = text.length; onPaint?.(); } };
    // A browser runs no frame in a background tab, so the answer stayed blank there.
    let finish = setTimeout(complete, duration + 100);
    const step = (now: number) => {
      // The reveal starts at its first frame: on a busy page that frame can come after the whole duration.
      if (began < 0) { began = now; clearTimeout(finish); finish = setTimeout(complete, duration + 100); }
      const fraction = Math.min(1, (now - began) / duration);
      const cut = fraction >= 1 ? text.length : wordEnd(text, from.length + Math.floor((text.length - from.length) * fraction));
      if (cut > painted) { paint(text.slice(0, cut)); painted = cut; onPaint?.(); }
      if (cut < text.length) frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => { cancelAnimationFrame(frame); clearTimeout(finish); };
  }, [text, unverified, live, evidence, sources, message, offset]);
  return <div ref={ref} className={'chat-answer' + (unverified ? ' unverified' : '')}/>;
}
