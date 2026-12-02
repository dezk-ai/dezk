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

const count = (tokens: number) => `${tokens.toLocaleString()} tokens`;
const share = (part: number, whole: number) => `${Math.round(part * 100 / whole)}%`;

/** The rows of the explanation: each fact only when the turn and its run recorded it. */
function contextRows(tokens: ChatTurn['context_tokens'], usage: RunUsage | null | undefined): [string, string][] {
  const rows: [string, string][] = [];
  if (tokens) {
    rows.push(['Context window', count(tokens.window)],
      ['Summary point', `${count(tokens.threshold)} (${share(tokens.threshold, tokens.window)} of the window)`],
      ['History', `about ${count(tokens.used)} · ${count(Math.max(0, tokens.threshold - tokens.used))} left`]);
  }
  if (usage?.largest_input_tokens) {
    rows.push(['Largest request', tokens ? `${count(usage.largest_input_tokens)} (${share(usage.largest_input_tokens, tokens.window)} of the window)`
      : count(usage.largest_input_tokens)]);
  }
  if (tokens?.caching_off) rows.push(['Cache', 'Off for this model']);
  else if (usage && usage.cache_read_tokens !== undefined && usage.input_tokens > 0) {
    rows.push(['Cache', `${share(usage.cache_read_tokens, usage.input_tokens)} of input read from cache`
      + (usage.cache_write_tokens ? ` · ${count(usage.cache_write_tokens)} written` : '')]);
  } else if (usage) rows.push(['Cache', "Not reported by this model's provider"]);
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
  const rows = contextRows(latest.context_tokens as ChatTurn['context_tokens'], usage);
  const percent = Math.min(100, latest.context_percent as number);
  const title = `Conversation context: ${percent}% of the point where earlier messages are summarized. `
    + 'At 100% the next message summarizes them, so the conversation can go on.';
  return <span className="pill-holder" ref={holder}>
    <button type="button" className={'status-pill context' + (percent >= 80 ? ' near' : '')} title={open ? undefined : title}
      aria-expanded={open} aria-controls="context-details" aria-label={`Conversation context: ${percent}% of the summary point`}
      onClick={() => setOpen(!open)}>
      <span aria-hidden="true">🧠</span> {percent}%
      <span className="pill-bar" aria-hidden="true"><span style={{width: `${percent}%`}}/></span>
    </button>
    {open && <div id="context-details" className="pill-details" role="dialog" aria-label="Conversation context">
      <p><strong>Conversation context · {percent}%</strong></p>
      <p className="muted">How close this conversation is to the point where its earlier messages are summarized. At 100%
        the next message summarizes the earlier messages, so the conversation can go on; the agent then reads the summary
        instead of them.</p>
      {rows.length > 0 && <table><tbody>
        {rows.map(([label, value]) => <tr key={label}><th scope="row">{label}</th><td>{value}</td></tr>)}
      </tbody></table>}
      {rows.length > 0 && <p className="muted">History counts the messages kept between replies. A reply's own steps,
        such as the documents it reads, count in its largest request and not in the history.</p>}
      <p className="muted">It is an estimate from the latest finished reply, and it changes when a reply finishes.</p>
    </div>}
  </span>;
}
