/* How full the open conversation is before its earlier messages are summarized (ADR 0290).
 * The host measures the history that the latest finished turn sent, in percent of its model's compaction
 * threshold; at 100 % the next turn summarizes. It is an estimate and updates when a turn finishes.
 * Owner 2026-11-18: a click or a tap opens the explanation, as the other status pills do.
 * Owner 2026-11-23: the explanation also gives the tokens: the window, the summary point, the history and what
 * is left of it, the latest reply's largest request, and whether the provider read input from its cache. */
import {useEffect, useRef, useState} from 'react';
import {useRunUsage, type RunUsage} from './run-usage';
import {useTurns} from './turns-store';
import type {ChatTurn} from './turn';

const compactFmt = new Intl.NumberFormat('en', {notation: 'compact', maximumFractionDigits: 1});
const fmtTokens = (tokens: number) => compactFmt.format(Math.max(0, Math.round(tokens))).toLowerCase();
const count = (tokens: number) => `${tokens.toLocaleString()} tokens`;
const share = (part: number, whole: number) => `${Math.round(part * 100 / whole)}%`;
const DIGITS = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9];

/** Rolling odometer percentage for the minimized pill. */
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

/** Separate metadata facts for the latest reply: context window, largest request, and prompt cache. */
function metaRows(tokens: ChatTurn['context_tokens'], usage: RunUsage | null | undefined): [string, string][] {
  const rows: [string, string][] = [];
  if (tokens?.window) {
    rows.push(['Context window', `${count(tokens.window)} (${share(tokens.threshold, tokens.window)} summary point)`]);
  }
  if (usage?.largest_input_tokens) {
    rows.push(['Largest request', tokens?.window
      ? `${count(usage.largest_input_tokens)} (${share(usage.largest_input_tokens, tokens.window)} of window)`
      : count(usage.largest_input_tokens)]);
  }
  if (tokens?.caching_off) {
    rows.push(['Cache', 'Off for this model']);
  } else if (usage && usage.cache_read_tokens !== undefined && usage.input_tokens > 0) {
    rows.push(['Cache', `${share(usage.cache_read_tokens, usage.input_tokens)} of input read from cache`
      + (usage.cache_write_tokens ? ` · ${count(usage.cache_write_tokens)} written` : '')]);
  } else if (usage) {
    rows.push(['Cache', "Not reported by this model's provider"]);
  }
  return rows;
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
  // Kept history vs compaction threshold stay internally consistent across headline, bar, and free space.
  const displayLimit = tokens?.threshold || 0;
  const usedTokens = tokens ? Math.max(0, tokens.used) : 0;
  const freeTokens = displayLimit > 0 ? Math.max(0, displayLimit - usedTokens) : 0;
  const usedPct = displayLimit > 0 ? Math.min(100, Math.round((usedTokens / displayLimit) * 100)) : Math.round(percent);
  const freePct = Math.max(0, 100 - usedPct);
  const fillRatio = displayLimit > 0 ? Math.min(1, usedTokens / displayLimit) : percent / 100;
  const meta = metaRows(tokens, usage);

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
            <strong className="context-meter-used">{displayLimit > 0 ? fmtTokens(usedTokens) : `${percent}%`}</strong>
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
          {(fillRatio > 0 || percent > 0) && <span className={'context-meter-seg seg-0' + tone}
            style={{transform: `scaleX(${Math.max(fillRatio, percent > 0 ? 0.025 : 0)})`}}/>}
        </div>

        {displayLimit > 0 && <ul className="context-meter-list">
          <li className="context-meter-item">
            <span aria-hidden="true" className={'context-meter-dot seg-0' + tone}/>
            <span className="context-meter-item-label">History</span>
            <span className="context-meter-item-tok num">{fmtTokens(usedTokens)}</span>
            <span className="context-meter-item-pct num">{usedPct}%</span>
          </li>
          <li className="context-meter-item is-free">
            <span aria-hidden="true" className="context-meter-dot is-free"/>
            <span className="context-meter-item-label">Free</span>
            <span className="context-meter-item-tok num">{fmtTokens(freeTokens)}</span>
            <span className="context-meter-item-pct num">{freePct}%</span>
          </li>
        </ul>}

        {meta.length > 0 && <dl className="context-meter-meta">
          {meta.map(([label, value]) => <div key={label} className="context-meter-meta-row">
            <dt>{label}</dt>
            <dd className="num">{value}</dd>
          </div>)}
        </dl>}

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
