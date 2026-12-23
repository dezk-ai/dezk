/* ADR 0178, Console v2: the chat header's run strip. It names the open conversation's
 * latest run: its state, its time, its steps, and after it ends its tokens and estimated cost.
 * While a run is in flight, Escape outside a text field asks the chat controller to cancel it.
 * The controller sends the run on RUN_STRIP_EVENT each time it draws the conversation.
 * After it ends, it also shows the model it used, as its rounds recorded it. */
import {memo, useEffect, useLayoutEffect, useRef, useState} from 'react';
import {createPortal} from 'react-dom';
import type {TurnState} from './turn';
import {clockLabel, costLabel, durationLabel, runModelLabel, tokenLabel, useRunUsage, type RunUsage} from './run-usage';
import {useModelDisplayNames} from './model-pill';
import {savedStamp} from './time';
import {useClock, useOnScreen} from './clock-store';

export const RUN_STRIP_EVENT = 'platform:run-strip', RUN_STOP_EVENT = 'platform:run-stop';
// The turn's state as the answer line shows it (ADR 0178), and 'canceling' while a stop is pending.
export type RunStripDetail = {run: string; state: TurnState | 'canceling';
  started_at?: number | null; finished_at?: number | null; calls: number} | null;

const LABELS: Record<TurnState | 'canceling', string> = {running: 'RUNNING', waiting: 'WAITING', canceling: 'STOPPING', done: 'DONE',
  failed: 'FAILED', paused: 'PAUSED', check: 'UNCHECKED', canceled: 'CANCELED'};
const WORDS: Record<TurnState | 'canceling', string> = {running: 'Running', waiting: 'Waiting', canceling: 'Stopping', done: 'Done',
  failed: 'Failed', paused: 'Paused', check: 'Unchecked', canceled: 'Canceled'};

/* The owner (2026-10-22): the header line is short (state, clock, cost); the run's other
 * facts are one click away in Run details. A non-modal popover: Escape, an outside click
 * or leaving it with Tab closes it, and Escape gives focus back to its button. */
type DetailProps = {id: string; state: TurnState | 'canceling'; calls: number; started: number | null; finished: number | null;
  usage: RunUsage | null | undefined; live: boolean; elapsed: number | null};
// Plain props, so a redraw of the same run (each history refresh sends a new detail) draws nothing here.
const RunDetails = memo(function RunDetails({id, state, calls, started, finished, usage, live, elapsed}: DetailProps) {
  const [open, setOpen] = useState(false), [place, setPlace] = useState<{left: number; top: number} | null>(null);
  const button = useRef<HTMLButtonElement>(null), box = useRef<HTMLDivElement>(null);
  const close = (focus = false) => { setOpen(false); if (focus) button.current?.focus(); };
  // The popover sits under its button and inside the window; it follows the button when the page moves.
  const follow = () => {
    const anchor = button.current?.getBoundingClientRect(), own = box.current?.getBoundingClientRect();
    if (!anchor) return;
    const height = own?.height || 0, below = anchor.bottom + 6 + height <= innerHeight - 8;
    setPlace({left: Math.max(8, Math.min(anchor.left, innerWidth - (own?.width || 0) - 8)), top: below ? anchor.bottom + 6 : Math.max(8, anchor.top - height - 6)});
  };
  useLayoutEffect(() => {
    if (!open) { setPlace(null); return; }
    follow();
    const outside = (event: PointerEvent) => {
      if (!box.current?.contains(event.target as Node) && !button.current?.contains(event.target as Node)) close();
    };
    document.addEventListener('pointerdown', outside, true);
    window.addEventListener('resize', follow);
    window.addEventListener('scroll', follow, true);
    return () => {
      document.removeEventListener('pointerdown', outside, true);
      window.removeEventListener('resize', follow); window.removeEventListener('scroll', follow, true);
    };
  }, [open]);
  // Placed once it has a size, then focused, so a screen reader reads it.
  const placed = useRef(false);
  useLayoutEffect(() => {
    if (!place) { placed.current = false; return; }
    if (!placed.current) { placed.current = true; follow(); box.current?.focus(); }
  }, [place]);
  useEffect(() => setOpen(false), [id]);
  const rows: [string, string][] = id === 'none' ? [['State', 'No runs yet']] : [['State', WORDS[state]]];
  if (elapsed !== null) rows.push(['Duration', durationLabel(elapsed) + (live ? ' so far' : '')]);
  if (usage) rows.push(['Model calls', String(usage.rounds)]);
  if (id !== 'none') rows.push(['Tool calls', String(calls)]);
  if (usage) rows.push(['Tokens', tokenLabel(usage.input_tokens + usage.output_tokens)], ['Input tokens', usage.input_tokens.toLocaleString()],
    ['Output tokens', usage.output_tokens.toLocaleString()]);
  if (usage && costLabel(usage)) rows.push(['Estimated cost', costLabel(usage)]);
  // A run with no price has tokens and no cost; no record shows nothing; Loading… only while the read is open.
  else if (!live && usage === undefined) rows.push(['Tokens and cost', 'Loading…']);
  const modelNames = useModelDisplayNames();
  const model = usage ? runModelLabel(usage, modelNames) : '';
  if (model) rows.push(['Model', model]);
  if (started) rows.push(['Started', savedStamp(started * 1000)]);
  if (finished && !live) rows.push(['Finished', savedStamp(finished * 1000)]);
  return <>
    <button ref={button} type="button" className="quiet run-strip-info" aria-label="Run details" title="Run details"
      aria-haspopup="dialog" aria-expanded={open} aria-controls={open ? 'run-details' : undefined} onClick={() => setOpen(value => !value)}>ⓘ</button>
    {open && createPortal(<div ref={box} id="run-details" className="run-details" role="dialog" aria-label="Run details" tabIndex={-1}
      style={place || {left: 0, top: 0, visibility: 'hidden'}}
      onKeyDown={event => { if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(true); } }}
      onBlur={event => { const next = event.relatedTarget as Node | null; if (next && !box.current?.contains(next) && !button.current?.contains(next)) close(); }}>
      <p className="cap run-details-title">Run details</p>
      <dl>{rows.map(([term, value]) => <div key={term}><dt>{term}</dt><dd className="num">{value}</dd></div>)}</dl>
    </div>, document.body)}
  </>;
});

/* The owner (2026-11-02): Simple mode hides the idle chat header, so the composer line carries the
 * latest run's details button; since 2026-11-03 Full mode does too on a wide screen. The run strip handles Escape. */
let latestRun: RunStripDetail = null;
export function RunInfo() {
  const [run, setRun] = useState<RunStripDetail>(() => latestRun);
  useEffect(() => {
    const listener = (event: Event) => setRun((event as CustomEvent<RunStripDetail>).detail);
    document.addEventListener(RUN_STRIP_EVENT, listener);
    return () => document.removeEventListener(RUN_STRIP_EVENT, listener);
  }, []);
  const live = !!run && ['running', 'waiting', 'canceling'].includes(run.state);
  const usage = useRunUsage(run?.run, !!run && !live);
  if (!run) return null;
  const elapsed = run.started_at && run.finished_at && !live ? run.finished_at - run.started_at : null;
  return <span className="composer-line-run"><RunDetails id={run.run} state={run.state} calls={run.calls} started={run.started_at ?? null}
    finished={run.finished_at ?? null} usage={usage} live={live} elapsed={elapsed}/></span>;
}

export function RunStrip() {
  const [run, setRun] = useState<RunStripDetail>(() => latestRun);
  const [display, shown] = useOnScreen<HTMLSpanElement>();
  useEffect(() => {
    const listener = (event: Event) => {
      const next = (event as CustomEvent<RunStripDetail>).detail;
      latestRun = next;
      setRun(prev => prev === next || (prev && next && prev.run === next.run && prev.state === next.state
        && prev.calls === next.calls && prev.started_at === next.started_at && prev.finished_at === next.finished_at)
        ? prev : next);
    };
    document.addEventListener(RUN_STRIP_EVENT, listener);
    return () => document.removeEventListener(RUN_STRIP_EVENT, listener);
  }, []);
  const live = !!run && ['running', 'waiting', 'canceling'].includes(run.state);
  const liveElapsed = useClock(at => live && run?.started_at ? Math.max(0, Math.round(at / 1000 - run.started_at)) : 0, live && shown);
  useEffect(() => {
    if (!live) return;
    const key = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (event.key !== 'Escape' || event.defaultPrevented || target?.closest('input, textarea, select, [contenteditable], dialog')) return;
      document.dispatchEvent(new CustomEvent(RUN_STOP_EVENT));
    };
    window.addEventListener('keydown', key);
    return () => window.removeEventListener('keydown', key);
  }, [live]);
  const usage = useRunUsage(run?.run, !!run && !live);
  if (!run) {
    return <span ref={display} className="run-strip num idle" aria-label="Latest run">
      <RunDetails id="none" state="done" calls={0} started={null} finished={null} usage={null} live={false} elapsed={null}/>
    </span>;
  }
  // The owner (2026-10-21): the header shows the run only. The model and its class are on the
  // composer line below, and every run uses the company's own key, so neither repeats here.
  // The owner (2026-10-22): the line is the state, a clock and the cost; the rest is in Run details.
  const elapsed = run.started_at ? live ? liveElapsed : run.finished_at ? run.finished_at - run.started_at : null : null;
  return <span ref={display} className={'run-strip num ' + run.state} aria-label="Latest run">
    {/* The owner (2026-11-02): a finished run shows no state or clock; Run details has both. */}
    {run.state !== 'done' && <span className="run-strip-state"><span className="run-strip-dot" aria-hidden="true"></span>{LABELS[run.state]}</span>}
    {elapsed !== null && run.state !== 'done' && <span className="run-strip-clock" title={durationLabel(elapsed)}>{clockLabel(elapsed)}</span>}
    {/* The owner (2026-11-02): the header shows no cost; Run details has it. */}
    <RunDetails id={run.run} state={run.state} calls={run.calls} started={run.started_at ?? null} finished={run.finished_at ?? null}
      usage={usage} live={live} elapsed={elapsed}/>
  </span>;
}
