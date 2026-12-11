/* #1160: how full the open conversation is before its earlier messages are summarized (ADR 0290).
 * The host measures the history that the latest finished turn sent, in percent of its model's compaction
 * threshold; at 100 % the next turn summarizes. It is an estimate and updates when a turn finishes.
 * #1259 (owner 2026-11-18): a click or a tap opens the explanation, as the other status pills do.
 * #1484 (owner 2026-11-23): the explanation also gives the tokens: the window, the summary point, the history and what
 * is left of it, the latest reply's largest request, and whether the provider read input from its cache. */
import {useEffect, useRef, useState} from 'react';
import {useRunUsage, type RunUsage} from './run-usage';
import {useTurns} from './turns-store';
import type {ChatTurn} from './turn';

const compactFmt = new Intl.NumberFormat('en', {notation: 'compact', maximumFractionDigits: 1});
const fmtTokens = (tokens: number) => compactFmt.format(Math.max(0, Math.round(tokens))).toLowerCase();
const DIGITS = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9];

/** Revolut-style rolling odometer percentage for the minimized pill. */
function RollingPercent({value}: {value: number}) {
  const rounded = Math.max(0, Math.round(Number.isFinite(value) ? value : 0));
  const chars = String(rounded).split('');
  return <span className="rolling-pct num">
    <span className="visually-hidden">{rounded}%</span>
    <span className="rolling-pct-visual" aria-hidden="true">
      {chars.map((ch, idx) => {
        const d = Number(ch);
        const place = chars.length - 1 - idx;
        return <span key={place} className="rolling-digit">
          <span className="rolling-wheel" style={{transform: `translateY(-${d * 10}%)`, transitionDelay: `${place * 40}ms`}}>
            {DIGITS.map(n => <span key={n} className="rolling-cell">{n}</span>)}
          </span>
        </span>;
      })}
      <span>%</span>
    </span>
  </span>;
}

type Segment = {key: string; label: string; tokens: number};

/** Builds real context segments from the turn's recorded token metrics and run usage. */
function buildSegments(tokens: ChatTurn['context_tokens'], usage: RunUsage | null | undefined, percent: number): {
  segments: Segment[]; used: number; limit: number;
} {
  if (!tokens) {
    return {segments: [], used: 0, limit: 0};
  }
  const limit = tokens.window || tokens.threshold;
  const segments: Segment[] = [];
  if (tokens.used > 0) segments.push({key: 'history', label: 'Messages', tokens: tokens.used});
  if (usage?.largest_input_tokens && usage.largest_input_tokens > tokens.used) {
    segments.push({key: 'context', label: 'Tools & files', tokens: usage.largest_input_tokens - tokens.used});
  }
  if (tokens.window > tokens.threshold) {
    segments.push({key: 'buffer', label: 'Summary headroom', tokens: tokens.window - tokens.threshold});
  }
  const used = tokens.used || Math.round(limit * (percent / 100));
  return {segments, used, limit};
}

export function ContextPill() {
  const {turns} = useTurns();
  const [open, setOpen] = useState(false);
  const holder = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (event: Event) => {
      if (event instanceof KeyboardEvent ? event.key === 'Escape' : !holder.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', close);
    document.addEventListener('keydown', close);
    return () => { document.removeEventListener('mousedown', close); document.removeEventListener('keydown', close); };
  }, [open]);
  const latest = [...turns].reverse().find(turn => typeof turn.context_percent === 'number');
  // The run's usage is read when the explanation opens, once for the page (run-usage batches and keeps it).
  const usage = useRunUsage(latest?.run as string | undefined, !!latest && open);
  if (!latest) return null;
  const tokens = latest.context_tokens as ChatTurn['context_tokens'];
  const percent = Math.min(100, Math.max(0, latest.context_percent as number));
  const tone = percent >= 95 ? ' full' : percent >= 80 ? ' near' : '';
  const {segments, used, limit} = buildSegments(tokens, usage, percent);
  const barSegments = segments.filter(s => s.key !== 'buffer');
  const displayLimit = tokens?.threshold || limit;
  const totalUsed = barSegments.reduce((sum, s) => sum + s.tokens, 0) || used;
  const freeTokens = Math.max(0, displayLimit - totalUsed);
  const freePct = Math.max(0, 100 - percent);
  let running = 0;
  const ends = barSegments.map(s => {
    running += Math.max(0, s.tokens);
    return displayLimit > 0 ? Math.min(1, running / displayLimit) : 0;
  });

  const radius = 7, circumference = 2 * Math.PI * radius;
  const offset = circumference * (1 - percent / 100);
  const title = `Conversation context: ${percent}% of the point where earlier messages are summarized. `
    + 'At 100% the next message summarizes them, so the conversation can go on.';

  const ring = <svg className={'context-ring' + tone} width="16" height="16" viewBox="0 0 16 16" aria-hidden="true" focusable="false">
    <circle className="context-ring-track" cx="8" cy="8" r={radius} fill="none" strokeWidth="2"/>
    {percent > 0 && <circle className="context-ring-fill" cx="8" cy="8" r={radius} fill="none" strokeWidth="2"
      strokeLinecap="round" strokeDasharray={circumference} strokeDashoffset={offset}
      transform="rotate(-90 8 8)"/>}
  </svg>;

  return <span className="pill-holder context-meter-root" ref={holder}>
    <button type="button" className={'status-pill context context-meter' + tone + (open ? ' is-open' : '')} title={open ? undefined : title}
      aria-expanded={open} aria-controls="context-details" aria-label={`Conversation context: ${percent}% of the summary point`}
      onClick={() => setOpen(!open)}>
      {ring}
      <RollingPercent value={percent}/>
    </button>
    {open && <div id="context-details" className="pill-details context-meter-card" role="dialog" aria-label="Conversation context">
      <div className="context-meter-body">
        <div className="context-meter-top">
          <p className="context-meter-headline num">
            <strong className="context-meter-used">{displayLimit > 0 ? fmtTokens(totalUsed) : `${percent}%`}</strong>
            {displayLimit > 0 && <span className="context-meter-limit">/ {fmtTokens(displayLimit)} tokens</span>}
          </p>
          <span className="context-meter-top-actions">
            <button type="button" className={'context-meter-compact-icon' + tone}
              title="run /compact" data-tip="run /compact" aria-label="run /compact"
              onClick={() => { setOpen(false); window.dispatchEvent(new Event('platform:compact')); }}>
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
                <path d="m15 15 6 6m-6-6v4.8m0-4.8h4.8M9 19.8V15m0 0H4.2M9 15l-6 6M15 4.2V9m0 0h4.8M15 9l6-6M9 4.2V9m0 0H4.2M9 9 3 3"/>
              </svg>
            </button>
            <button type="button" className="context-meter-min-icon"
              title="Minimize" aria-label="Minimize context breakdown"
              onClick={() => setOpen(false)}>
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
                <path d="M5 12h14"/>
              </svg>
            </button>
          </span>
        </div>

        <div className="context-meter-bar" aria-hidden="true">
          {barSegments.map((seg, i) => ({seg, i})).reverse().map(({seg, i}) => (
            <span key={seg.key} className={'context-meter-seg seg-' + Math.min(i, 3) + tone}
              style={{transform: `scaleX(${Math.max(ends[i], percent > 0 ? 0.025 : 0)})`}}/>
          ))}
          {barSegments.map((seg, i) => (
            <span key={seg.key + '-gap'} className="context-meter-gap"
              style={{left: `${Math.max(ends[i] * 100, percent > 0 ? 2.5 : 0)}%`}}/>
          ))}
        </div>

        <ul className="context-meter-list">
          {barSegments.map((seg, i) => {
            const segPct = displayLimit > 0 ? Math.round((seg.tokens / displayLimit) * 100) : 0;
            return <li key={seg.key} className="context-meter-item">
              <span aria-hidden="true" className={'context-meter-dot seg-' + Math.min(i, 3) + tone}/>
              <span className="context-meter-item-label">{seg.label}</span>
              <span className="context-meter-item-tok num">{fmtTokens(seg.tokens)}</span>
              <span className="context-meter-item-pct num">{segPct}%</span>
            </li>;
          })}
          {displayLimit > 0 && <li className="context-meter-item is-free">
            <span aria-hidden="true" className="context-meter-dot is-free"/>
            <span className="context-meter-item-label">Free</span>
            <span className="context-meter-item-tok num">{fmtTokens(freeTokens)}</span>
            <span className="context-meter-item-pct num">{freePct}%</span>
          </li>}
        </ul>

        {tone && <p className={'context-meter-warn' + tone}>
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4M12 17h.01"/></svg>
          {tone === ' full' ? 'Almost full. Older messages will be summarized.' : 'Nearing the limit. Compact to free up space.'}
        </p>}
      </div>

      <button type="button" className="context-meter-collapse" aria-expanded="true" aria-controls="context-details"
        aria-label="Hide context breakdown" onClick={() => setOpen(false)}>
        {ring}
        <span className="num context-meter-pill-pct">{percent}%</span>
        <span className="context-meter-spacer"/>
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
      </button>
    </div>}
  </span>;
}
