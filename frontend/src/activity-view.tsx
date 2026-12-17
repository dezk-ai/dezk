/* ADR 0178: the company activity view, for a member with the Activity viewer role.
 * People come from the control plane and bots from the content service, both metadata only:
 * presence, each bot's state, tool names, run times, and model. The page never asks for a
 * message, a tool argument, a result, a file, or a screen, and the reads tell no member. */
import {useEffect, useMemo, useRef, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {timeOfDay} from './time';
import {useClock} from './clock-store';
import {usePhone} from './media-queries';
import {ConfirmButton} from './confirm';
import {pollVisible} from './polling';
import {readWithTimeout} from './read-timeout';
// docs/editions.md: an extension can replace the notes of this page with slot text; the open edition shows its own text.
import {slotText} from './slots';

type Run = {start: number; end: number | null; outcome: string | null; failure?: string};
type BotLane = {owner: string; bot: string | null; name: string | null; model: string | null; state: string; since: number | null;
  last_signal: number | null; tool: string | null; next_run: number | null; runs: Run[]; acknowledged?: boolean;
  input_tokens?: number | null; output_tokens?: number | null; estimated_micro_usd?: number | null; unpriced?: boolean};
type BotFeed = {schema: 1; at: number; window_seconds: number; step_seconds: number; lost_after_seconds: number;
  rules: Record<string, string>; bots: BotLane[]; reach_days?: number | null; history_limit?: number; history_truncated?: boolean;
  /** ADR 0195: the login may stop a member's running turn; the server checks again. */
  can_stop?: boolean};
type Person = {subject: string; name: string; state?: string; last_seen?: number | null};
type PeopleFeed = {schema: 1; at: number; presence: boolean; rules: Record<string, string>; update_seconds: number; people: Person[]};
type Read = (action: string, values: unknown, signal?: AbortSignal) => Promise<unknown>;
type Stream = (onData: (value: unknown) => void, signal: AbortSignal) => Promise<void>;

const BOT_LABEL: Record<string, string> = {running: 'Running', lost: 'Lost', failed: 'Failed', scheduled: 'Scheduled', idle: 'Idle'};
const PERSON_LABEL: Record<string, string> = {active: 'Active', idle: 'Idle', no_signal: 'No signal', offline: 'Offline'};
const PEOPLE_MS = 60000;
// ADR 0178: the last hour is live; a longer range, up to the company's reach, is read every 30 s.
const RANGES = [{seconds: 3600, label: 'Last hour', span: '60 min'}, {seconds: 86400, label: '24 hours', span: '24 h'},
  {seconds: 7 * 86400, label: '7 days', span: '7 days'}, {seconds: 30 * 86400, label: '30 days', span: '30 days'}];
const HISTORY_MS = 30000;
// The view accepts a history result for at most sixty seconds, independent of adapter steps.
const HISTORY_READ_BUDGET_MS = 60000;
// The axis labels of each range, placed at equal steps from the start of the strip to its end.
const TICKS: Record<number, string[]> = {3600: ['−60 min', '−45', '−30', '−15', 'now'], 86400: ['−24 h', '−18', '−12', '−6', 'now'],
  [7 * 86400]: ['−7 days', 'now'], [30 * 86400]: ['−30 days', 'now']};
// The colour key under the lanes; every cell colour also has a word.
const KEY: [string, string][] = [['running', 'Running now'], ['ran', 'Ran'], ['failed', 'Failed'], ['lost', 'Lost'], ['', 'No run']];
const reachDays = (days: number) => days === 1 ? '1 day' : `${days} days`;
// No update for this long means the feed stopped: the page says STALE.
const STALE_MS = 15000;

// Times in the member's zone, as the top bar names it, or in UTC with the Z suffix.
function clock(at: number | null | undefined, utc: boolean, seconds = false) {
  return at ? timeOfDay(at * 1000, {seconds, utc}) : '—';
}
function tokens(lane: BotLane) {
  if (lane.input_tokens == null && lane.output_tokens == null) return '—';
  const total = (lane.input_tokens || 0) + (lane.output_tokens || 0);
  return (total >= 10000 ? `${(total / 1000).toFixed(1)}k` : String(total)) + ' tokens';
}
function cost(lane: BotLane) {
  if (lane.estimated_micro_usd == null) return '—';
  // A model without a price is not free.
  if (lane.unpriced && !lane.estimated_micro_usd) return 'no price';
  return '$' + (lane.estimated_micro_usd / 1e6).toFixed(4) + (lane.unpriced ? ' + unpriced' : '');
}
const lastFailure = (lane: BotLane) => [...lane.runs].reverse().find(run => run.outcome === 'failed')?.failure;
// "2m14s", as the phone cards show a run's time so far.
function runFor(seconds: number) {
  const whole = Math.max(0, Math.round(seconds));
  return `${Math.floor(whole / 60)}m${String(whole % 60).padStart(2, '0')}s`;
}
function age(seconds: number) {
  return seconds < 60 ? `${Math.max(0, Math.round(seconds))} s` : seconds < 3600 ? `${Math.round(seconds / 60)} min` : `${Math.round(seconds / 3600)} h`;
}

// ADR 0178: a phone shows the last 15 min of the live hour as the strip of each bot.
const PHONE_STRIP_SECONDS = 900;

// Only the latest open run can describe the lane's current running or lost state.
function activeRun(lane: BotLane, run: Run) {
  if (run.end !== null || (lane.state !== 'running' && lane.state !== 'lost')) return false;
  for (let index = lane.runs.length - 1; index >= 0; index--) {
    if (lane.runs[index].end === null) return lane.runs[index] === run;
  }
  return false;
}
function openRunLabel(lane: BotLane, run: Run) {
  return activeRun(lane, run) ? lane.state : 'No end recorded';
}

/* One cell per minute: the worst thing that happened in it. */
function cells(lane: BotLane, feed: BotFeed) {
  const count = Math.round(feed.window_seconds / feed.step_seconds), start = feed.at - feed.window_seconds;
  const out: string[] = Array(count).fill('');
  for (const run of lane.runs) {
    const end = run.end ?? (activeRun(lane, run) ? feed.at : run.start);
    const first = Math.max(0, Math.floor((run.start - start) / feed.step_seconds));
    const last = Math.min(count - 1, Math.floor((end - start) / feed.step_seconds));
    for (let index = first; index <= last; index++) if (!out[index]) out[index] = 'ran';
    if (run.end !== null && run.outcome === 'failed') out[last] = 'failed';
  }
  if (lane.state === 'running' || lane.state === 'lost') out[count - 1] = lane.state;
  return out;
}

function Mark({kind, state}: {kind: 'bot' | 'person'; state: string}) {
  return <span className={`activity-mark ${kind}-${state}`} aria-hidden="true"></span>;
}

function ActivityAge({receivedAt}: {receivedAt: number}) {
  const now = useClock(at => at);
  return <>{` · ${Math.max(0, Math.round((now - receivedAt) / 1000))} s ago`}</>;
}

function LiveRunDuration({since}: {since: number}) {
  const now = useClock(at => at);
  return <span className="num"> {runFor(now / 1000 - since)}</span>;
}

function LivePersonAge({lastSeen}: {lastSeen: number}) {
  const now = useClock(at => at);
  return <>{age(now / 1000 - lastSeen)}</>;
}

/** Callbacks identify the source subscription. Keep them stable for the same source.
 * Replacing a callback stops the previous source, including its pending reads. */
export function ActivityView({read, stream}: {read: Read; stream: Stream}) {
  const element = useRef<HTMLDivElement>(null);
  const [bots, setBots] = useState<BotFeed | null>(null);
  const [people, setPeople] = useState<PeopleFeed | null>(null);
  const [error, setError] = useState('');
  const [view, setView] = useState<'lanes' | 'table'>('lanes');
  const [utc, setUtc] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [person, setPerson] = useState<string | null>(null);
  const received = useRef(0);
  const [range, setRange] = useState(3600);
  // Only re-render the dashboard on the clock when staleness transitions or while the received ref needs its first tick.
  const staleLimit = range === 3600 ? STALE_MS : HISTORY_MS + HISTORY_READ_BUDGET_MS + STALE_MS;
  const stale = useClock(at => !!bots && received.current > 0 && at - received.current > staleLimit);
  // Console v2: a phone shows the live hour as cards; lanes, the table and history need a wider screen.
  const phone = usePhone();
  const [show, setShow] = useState<'all' | 'attention' | 'running'>('all');
  useEffect(() => { if (phone) { setRange(3600); setView('lanes'); } }, [phone]);
  const [reach, setReach] = useState<number | null>(null);
  const span = RANGES.find(item => item.seconds === (bots?.window_seconds || range))?.span || '60 min';
  useEffect(() => { if (bots && bots.reach_days !== undefined) setReach(bots.reach_days ?? null); }, [bots?.reach_days]);
  useEffect(() => {
    // A longer range is history: read every 30 s, capped by the server at the company's reach.
    if (range === 3600) return;
    const target = element.current;
    if (!target) return;
    const controller = new AbortController();
    const load = async () => {
      try {
        const feed = await readWithTimeout(signal => read('activity_state', {range}, signal), controller.signal, HISTORY_READ_BUDGET_MS) as BotFeed;
        if (!controller.signal.aborted) { setBots(feed); setError(''); received.current = Date.now(); }
      } catch (_) { if (!controller.signal.aborted) setError('Agent activity is unavailable. Retrying…'); }
    };
    const stopPoll = pollVisible(load, {selector: target, intervalMs: HISTORY_MS, discover: false});
    return () => { stopPoll(); controller.abort(); };
  }, [range, read]);
  useEffect(() => {
    if (range !== 3600) return;
    // One stream per open page; it reconnects after its two minutes or an interruption.
    let stop = false, failures = 0;
    const controller = {current: null as AbortController | null};
    (async () => {
      while (!stop) {
        controller.current = new AbortController();
        const opened = Date.now();
        try {
          await stream(feed => {
            if (stop) return;
            setBots(feed as BotFeed); setError(''); received.current = Date.now(); failures = 0;
          }, controller.current.signal);
        } catch (exc) {
          if (stop || (exc as Error).name === 'AbortError') return;
          setError('Agent activity is unavailable. Retrying…');
          failures = Math.min(failures + 1, 6);
        }
        // A stream that ended at once is not reopened in a tight loop.
        const pause = failures ? Math.min(30000, 1000 * 2 ** failures) : Math.max(0, 1000 - (Date.now() - opened));
        await new Promise(resolve => window.setTimeout(resolve, pause));
      }
    })();
    return () => { stop = true; controller.current?.abort(); };
  }, [stream, range]);
  useEffect(() => {
    const target = element.current;
    if (!target) return;
    const controller = new AbortController();
    const load = async () => {
      try {
        const feed = await readWithTimeout(async signal => {
          const response = await fetch('/company/activity-view/people', {credentials: 'same-origin', headers: {Accept: 'application/json'}, signal});
          if (!response.ok) throw new Error(String(response.status));
          return await response.json() as PeopleFeed;
        }, controller.signal);
        if (!controller.signal.aborted) setPeople(feed);
      } catch (_) { if (!controller.signal.aborted) setError('People are unavailable.'); }
    };
    const stopPoll = pollVisible(load, {selector: target, intervalMs: PEOPLE_MS, discover: false});
    return () => { stopPoll(); controller.abort(); };
  }, []);

  const lanes = useMemo(() => {
    const byOwner = new Map<string, BotLane[]>();
    for (const lane of bots?.bots || []) byOwner.set(lane.owner, [...(byOwner.get(lane.owner) || []), lane]);
    const known = new Set((people?.people || []).map(person => person.subject));
    const rows: {person: Person; bots: BotLane[]}[] = (people?.people || []).map(person => ({person, bots: byOwner.get(person.subject) || []}));
    for (const [owner, list] of byOwner) if (!known.has(owner)) rows.push({person: {subject: owner, name: 'Former member'}, bots: list});
    return rows;
  }, [bots, people]);
  // On a phone, Attention and Running keep only the people and bots in that state.
  const keep = (lane: BotLane) => show === 'all' || (show === 'running' ? lane.state === 'running'
    : (lane.state === 'failed' && !lane.acknowledged) || lane.state === 'lost');
  // Wide screens filter the lanes and the table the same way.
  const shown = show === 'all' ? lanes
    : lanes.map(row => ({...row, bots: row.bots.filter(keep)})).filter(row => row.bots.length);
  const running = (bots?.bots || []).filter(lane => lane.state === 'running').length;
  const delay = bots && received.current ? (received.current / 1000 - bots.at) : null;
  const attention = (bots?.bots || []).filter(lane => (lane.state === 'failed' && !lane.acknowledged) || lane.state === 'lost');
  const [acking, setAcking] = useState('');
  async function acknowledge(lane: BotLane) {
    setAcking(key(lane));
    try {
      await read('activity_ack', {owner: lane.owner, bot: lane.bot, at: lane.since});
      setBots(feed => feed && {...feed, bots: feed.bots.map(item => key(item) === key(lane) ? {...item, acknowledged: true} : item)});
    } catch (_) { setError('The failure was not acknowledged. Try again.'); }
    finally { setAcking(''); }
  }
  // ADR 0195: an administrator with the view and member management stops a running turn.
  const [stopping, setStopping] = useState('');
  const [stopped, setStopped] = useState<Record<string, string>>({});
  async function stopRun(lane: BotLane) {
    setStopping(key(lane));
    try {
      const answer = await read('activity_stop', {owner: lane.owner, bot: lane.bot, since: lane.since}) as {state?: string};
      setStopped(value => ({...value, [key(lane)]: answer?.state === 'finished' ? 'The run had already finished.'
        : answer?.state === 'stopping' ? 'Stop sent. The run ends soon, or it already ended for another reason. The activity list shows how it ended.' : 'Stopped. The member sees that an administrator stopped it.'}));
    } catch (_) {
      setStopped(value => ({...value, [key(lane)]: 'The run was not stopped. It may have finished; the page updates in a moment.'}));
    } finally { setStopping(''); }
  }
  const canStop = (lane: BotLane) => !!bots?.can_stop && range === 3600 && !!lane.since && ['running', 'lost'].includes(lane.state);
  const unacked = attention.filter(lane => lane.state === 'failed');
  async function acknowledgeAll() { for (const lane of unacked) await acknowledge(lane); }
  const nameOf = (subject: string) => lanes.find(row => row.person.subject === subject)?.person.name || 'Former member';
  const botName = (lane: BotLane) => lane.name || 'Deleted agent';
  const key = (lane: BotLane) => lane.owner + ':' + (lane.bot || 'default');
  // The reason for a bot's state in plain words, from the read the page already has.
  const why = (lane: BotLane) => {
    const last = lane.runs.at(-1);
    if (lane.state === 'running') return `Running since ${clock(lane.since, utc)}. Last signal at ${clock(lane.last_signal, utc, true)}.`
      + (lane.tool ? ` Latest tool: ${lane.tool}.` : '');
    if (lane.state === 'failed') return `Failed: ${lastFailure(lane) || 'the host recorded no reason'}`.replace(/\.?$/, '.')
      + (last?.end ? ` The run ended at ${clock(last.end, utc)}.` : '') + (lane.acknowledged ? ' A viewer acknowledged the failure.' : '');
    if (lane.state === 'lost') return `Lost: the run is still open, but there has been no signal for over ${age(bots?.lost_after_seconds || 300)}.`
      + (lane.last_signal ? ` Last signal at ${clock(lane.last_signal, utc)}.` : '');
    if (lane.state === 'scheduled') return `Scheduled: the next routine runs at ${clock(lane.next_run, utc)}.`;
    return (last?.end === null ? 'Idle: no current activity recorded. ' : 'Idle: no run in progress. ') + (!last ? `No run in the last ${span}.`
      : last.end === null ? 'A historical run has no recorded end.' : last.outcome === 'completed' ? 'Last run finished normally.'
      : last.outcome === 'failed' ? 'Last run failed.' : last.outcome === 'canceled' ? 'Last run was stopped.'
      : last.outcome === 'round_limit' ? 'Last run stopped at its step limit.' : last.outcome === 'unverified' ? 'Last run finished without a verified answer.'
      : 'Last run ended.');
  };
  const openPerson = (subject: string) => { setPerson(subject); setOpen(null); };
  const detail = (lane: BotLane) => <div className="activity-detail" id={'activity-detail-' + key(lane)}>
    <div className="activity-why"><p className="cap">Why this state</p><p>{why(lane)}</p>
      {person !== lane.owner && <button type="button" className="activity-link activity-owner-link" onClick={() => openPerson(lane.owner)}>Open {nameOf(lane.owner)} ›</button>}
      {canStop(lane) && !stopped[key(lane)] && <ConfirmButton label="Stop run" confirm="Stop run" cancel="Keep running" danger
        disabled={stopping === key(lane)} className="secondary activity-stop"
        question={`Stop this run of ${botName(lane)}? ${nameOf(lane.owner)} will see that a company administrator stopped it. ${slotText('activity.stop-help', 'Steps the agent already started may still complete.')}`}
        onConfirm={() => stopRun(lane)}/>}
      {stopped[key(lane)] && <p className="muted small activity-stop-result" role="status">{stopped[key(lane)]}</p>}</div>
    <dl className="activity-facts">
      <dt>Model</dt><dd className="num">{lane.model || 'Company default'}</dd>
      <dt>Last {span}</dt><dd className="num">{tokens(lane)} · {cost(lane)}{lane.input_tokens != null ? ` · ${lane.input_tokens} in, ${lane.output_tokens || 0} out` : ''}</dd>
      <dt>Latest tool</dt><dd className="num">{lane.tool || '—'}</dd>
      <dt>Next routine</dt><dd className="num">{clock(lane.next_run, utc)}</dd>
      <dt>Owner</dt><dd>{nameOf(lane.owner)}</dd>
    </dl>
    <table className="audit-table activity-runs"><thead><tr><th>Started</th><th>Ended</th><th>Outcome</th><th>Failure</th></tr></thead>
      <tbody>{lane.runs.length ? [...lane.runs].reverse().map((run, index) => <tr key={index}><td className="num">{clock(run.start, utc, true)}</td>
        <td className="num">{run.end !== null ? clock(run.end, utc, true) : openRunLabel(lane, run)}</td><td>{run.outcome || '—'}</td><td>{run.failure || ''}</td></tr>)
        : <tr><td colSpan={4} className="muted">No runs in the last {span}.</td></tr>}</tbody></table>
  </div>;
  const botRow = (lane: BotLane) => <div key={key(lane)} className="activity-bot">
    <button type="button" className="activity-bot-row" aria-expanded={open === key(lane)} aria-controls={'activity-detail-' + key(lane)}
      onClick={() => setOpen(open === key(lane) ? null : key(lane))}>
      <span className="activity-bot-name">{botName(lane)}</span>
      <span className={'activity-state bot-' + lane.state + (lane.state === 'failed' && !lane.acknowledged ? ' unacknowledged' : '')}><Mark kind="bot" state={lane.state}/>{BOT_LABEL[lane.state]}
        {phone && lane.state === 'running' && lane.since ? <LiveRunDuration since={lane.since}/> : null}
        {phone && lane.state === 'scheduled' && lane.next_run ? <span className="num"> {clock(lane.next_run, utc)}</span> : null}</span>
      <span className={'activity-cells' + (range === 3600 ? ' live' : '')} aria-hidden="true">{bots && (list => list.map((cell, index) =>
        <span key={index} className={'cell ' + cell + (range === 3600 && (list.length - index) * bots.step_seconds > PHONE_STRIP_SECONDS ? ' early' : '')
          + (stale ? ' frozen' : '')}></span>))(cells(lane, bots))}</span>
      <span className="num muted small activity-tool">{lane.tool || (lane.input_tokens != null ? `${tokens(lane)} · ${cost(lane)}` : '')}</span></button>
    {open === key(lane) && detail(lane)}</div>;
  const presence = (subject: Person) => <span className="activity-presence">{subject.state && <span className={'activity-state person-' + subject.state}><Mark kind="person" state={subject.state}/>{PERSON_LABEL[subject.state]}</span>}
    {subject.last_seen ? <span className="muted small num">{phone ? <LivePersonAge lastSeen={subject.last_seen}/> : `seen ${clock(subject.last_seen, utc)}`}</span> : null}</span>;
  const axis = <div className="activity-axis num" aria-hidden="true"><span></span><span></span>
    <span className="activity-ticks">{(TICKS[bots?.window_seconds || range] || TICKS[3600]).map((label, index, all) =>
      <span key={label} style={{left: `${100 * index / (all.length - 1)}%`}}>{label}</span>)}</span><span></span></div>;
  // The person page, from the same two reads: presence, and that person's bots and runs over the chosen range.
  const page = person ? lanes.find(row => row.person.subject === person) : undefined;
  const personPage = (row: {person: Person; bots: BotLane[]}) => {
    const runs = row.bots.flatMap(lane => lane.runs.map(run => ({lane, run}))).sort((a, b) => b.run.start - a.run.start);
    return <div className="activity-person-page">
      <p className="activity-person-nav"><button type="button" className="secondary" onClick={() => setPerson(null)}>‹ All people</button>
        <strong>{row.person.name}</strong></p>
      <section className="activity-panel" aria-label="Person"><h3 className="cap">Person</h3>
        <dl className="activity-facts"><dt>Name</dt><dd>{row.person.name}</dd>
          {people?.presence !== false && <><dt>Presence</dt><dd>{presence(row.person)}</dd></>}
          <dt>History</dt><dd>Not kept for people</dd>
          <dt>Agents</dt><dd className="num">{row.bots.length}</dd>
          <dt>Runs in {span}</dt><dd className="num">{runs.length}</dd>
          <dt>Failed</dt><dd className={'num' + (runs.some(item => item.run.outcome === 'failed') ? ' activity-fail' : '')}>{runs.filter(item => item.run.outcome === 'failed').length}</dd></dl></section>
      <section className="activity-panel activity-lanes" aria-label="Agent lanes"><h3 className="cap">Agent lanes · last {span}</h3>
        {!phone && axis}
        {row.bots.length ? row.bots.map(botRow) : <p className="muted small">No agent activity in the last {span}.</p>}</section>
      <section className="activity-panel" aria-label="Runs"><h3 className="cap">Runs · last {span}</h3>
        <div className="activity-table-wrap"><table className="audit-table activity-person-runs"><thead><tr><th>Started</th><th>Agent</th><th>Outcome</th><th>Time</th><th>Failure</th></tr></thead>
          <tbody>{runs.length ? runs.map(({lane, run}, index) => <tr key={index}><td className="num">{clock(run.start, utc, true)}</td><td>{botName(lane)}</td>
            <td>{run.outcome || (run.end !== null ? '—' : openRunLabel(lane, run))}</td><td className="num">{run.end !== null ? runFor(run.end - run.start) : openRunLabel(lane, run)}</td><td>{run.failure || ''}</td></tr>)
            : <tr><td colSpan={5} className="muted">No runs in the last {span}.</td></tr>}</tbody></table></div></section>
    </div>;
  };
  const count = (state: string) => (bots?.bots || []).filter(lane => lane.state === state).length;
  const people_ = (state: string) => (people?.people || []).filter(item => item.state === state).length;
  return <div ref={element} className={'activity-view' + (phone ? '' : ' wide')}>
    <div className="activity-status" role="status">
      {stale ? <span className="activity-stale"><Mark kind="bot" state="lost"/>STALE · last data {clock(received.current / 1000, utc, true)}</span>
        : <span>{bots && range === 3600 && <span className="live-dot" aria-hidden="true"></span>}Updated {clock(bots?.at, utc, true)}
          {/* A phone prints the feed delay once, in the rule line, and counts no seconds (owner, 2026-10-19). */}
          {!phone && delay !== null ? ` · feed delay ${delay.toFixed(1)} s` : ''}
          {!phone && bots && received.current ? <ActivityAge receivedAt={received.current}/> : ''}</span>}
      <span className="activity-spacer"></span>
      {!phone && bots && !page && <div className="activity-switch activity-filter" role="group" aria-label="Show">
        {([['all', 'Everyone'], ['attention', `Needs attention ${attention.length}`], ['running', `Running now ${running}`]] as const)
          .map(([value, label]) => <button key={value} type="button" className="secondary" aria-pressed={show === value} onClick={() => setShow(value)}>{label}</button>)}</div>}
      {!page && <div className="activity-switch" role="group" aria-label="View">
        <button type="button" className="secondary" aria-pressed={view === 'lanes'} onClick={() => setView('lanes')}>Lanes</button>
        <button type="button" className="secondary" aria-pressed={view === 'table'} onClick={() => setView('table')}>Table</button></div>}
      <label className="activity-range">Range <select value={range} aria-label="Range" onChange={event => setRange(Number(event.target.value))}>
        {RANGES.map(item => <option key={item.seconds} value={item.seconds} disabled={item.seconds > 3600 && item.seconds > (reach || 0) * 86400}>{item.label}</option>)}</select></label>
      <label className="check"><input type="checkbox" checked={utc} onChange={event => setUtc(event.target.checked)}/> UTC</label>
    </div>
    {/* ADR 0178 phone form: the feed delay and the lost rule on one line; every rule stays under "How states are decided". */}
    {bots && <p className="muted small num activity-rules-line">Feed delay {delay !== null ? `${delay.toFixed(1)} s` : '—'} · lost after {age(bots.lost_after_seconds)} with no signal
      {range === 3600 ? ` · strips show the last ${age(PHONE_STRIP_SECONDS)}` : ''}</p>}
    <p className="muted small activity-reach">{range === 3600 ? 'Live: the last hour.' : `History: the last ${span}, read every 30 s.`}
      {reach ? ` Your company shows agent runs from up to the last ${reachDays(reach)}.` : ''}</p>
    {bots?.history_truncated && <p className="activity-banner activity-history-partial" role="status">
      Only the newest {(bots.history_limit ?? 5000).toLocaleString('en-US')} activity records are shown. This range is incomplete.</p>}
    {stale && <p className="activity-banner" role="alert">Updates stopped. The states below are from {clock(received.current / 1000, utc, true)} and may be out of date.</p>}
    {error && <p className="error" role="alert">{error}</p>}
    {people && !people.presence && <p className="muted activity-presence-off">Presence is off for this company: people are listed without whether they are active.</p>}
    {phone && attention.length > 0 && <section className="activity-attention" aria-labelledby="activity-attention-title">
      <h3 id="activity-attention-title">Needs attention · {attention.length}</h3>
      <ul>{attention.map(lane => <li key={key(lane)}><div className="activity-attention-head"><Mark kind="bot" state={lane.state}/><strong>{botName(lane)}</strong> of {nameOf(lane.owner)} · {BOT_LABEL[lane.state]}
        {lane.since ? ` since ${clock(lane.since, utc)}` : ''}{lane.state === 'lost' && lane.last_signal ? ` · last signal ${age(bots!.at - lane.last_signal)} ago` : ''}
        {lane.state === 'failed' && <button type="button" className="secondary" disabled={acking === key(lane)} onClick={() => acknowledge(lane)}>Acknowledge</button>}</div>
        {lane.state === 'failed' && <p className="activity-failure">{lastFailure(lane) || 'The run failed; the host recorded no reason.'}</p>}</li>)}</ul>
      {unacked.length > 1 && <button type="button" className="secondary activity-ack-all" disabled={!!acking} onClick={acknowledgeAll}>
        {unacked.length === 2 ? 'Acknowledge both' : `Acknowledge all ${unacked.length}`}</button>}</section>}
    {phone && bots && !page && <>
      <div className="activity-show" role="group" aria-label="Show">
        {([['all', 'Everyone'], ['attention', `Attention ${attention.length}`], ['running', `Running ${running}`]] as const)
          .map(([value, label]) => <button key={value} type="button" className="secondary" aria-pressed={show === value} onClick={() => setShow(value)}>{label}</button>)}</div>
      <dl className="activity-summary num">{[
        ['running', count('running'), 'bot-running'],
        ['failed', count('failed'), 'bot-failed'],
        ['lost', count('lost'), 'bot-lost'],
        ['active', people_('active'), '']].map(([label, value, tone]) =>
          <div key={label as string}><dd className={tone as string}>{value}</dd><dt>{label}</dt></div>)}</dl>
      <p className="cap activity-people-cap">People · last {age(PHONE_STRIP_SECONDS)}</p></>}
    <div className="activity-body">
    <div className="activity-main">
    {page ? personPage(page) : view === 'lanes' ? <div className="activity-lanes">
      {/* The axis sits over the strips, with quarter marks. */}
      {axis}
      {shown.map(({person: subject, bots: owned}) => <section key={subject.subject} className="activity-person" aria-label={subject.name}>
        <div className="activity-person-head"><button type="button" className="activity-link activity-person-link" title="Open person page" onClick={() => openPerson(subject.subject)}>{subject.name}</button>
          {presence(subject)}
          {!owned.length && <span className="muted small activity-none">No agent activity in the last {phone ? age(PHONE_STRIP_SECONDS) : span}.</span>}</div>
        {owned.map(botRow)}
      </section>)}
      {bots && show !== 'all' && !shown.length && <p className="muted activity-filter-none">{show === 'running' ? 'No agent is running now.' : 'No agent needs attention.'}</p>}
      {/* The colour key of the strips. */}
      {!phone && <p className="activity-key muted small" aria-label="Colour key">{KEY.map(([cell, label]) =>
        <span key={label}><span className={'activity-swatch ' + (cell || 'empty')} aria-hidden="true"></span>{label}</span>)}</p>}
    </div> : <div className="activity-table-wrap"><table className="audit-table activity-table"><thead><tr><th>Person</th><th>Presence</th><th>Agent</th><th>State</th><th>Since</th><th>Latest tool</th><th>Runs in {span}</th><th>Tokens</th><th>Cost</th><th>Model</th></tr></thead>
      <tbody>{shown.flatMap(({person: subject, bots: owned}) => (owned.length ? owned : [null]).map((lane, index) => <tr key={subject.subject + index}>
        <td>{index === 0 ? subject.name : ''}</td><td>{index === 0 && subject.state ? PERSON_LABEL[subject.state] : ''}</td>
        <td>{lane ? botName(lane) : '—'}</td><td>{lane ? BOT_LABEL[lane.state] : ''}</td><td className="num">{lane ? clock(lane.since, utc) : ''}</td>
        <td className="num">{lane?.tool || ''}</td><td className="num">{lane ? lane.runs.length : ''}</td><td className="num">{lane ? tokens(lane) : ''}</td><td className="num">{lane ? cost(lane) : ''}</td><td className="num">{lane?.model || ''}</td></tr>))}</tbody></table></div>}
    </div>
    {/* The right column of a wide screen: counts by state, what needs attention, and where the data comes from. */}
    {!phone && <aside className="activity-aside" aria-label="Summary">
      <section className="activity-panel activity-now" aria-label="Now"><h3 className="cap">Now</h3>
        <dl className="num">{([...(people?.presence ? [['People active', people_('active'), ''], ['People idle', people_('idle'), ''],
          ['No signal', people_('no_signal'), 'activity-lost'], ['Offline', people_('offline'), '']] : []),
          ['Agents running', count('running'), 'activity-run'], ['Scheduled', count('scheduled'), ''], ['Failed', count('failed'), 'activity-fail'],
          ['Lost', count('lost'), 'activity-lost'], ['Idle', count('idle'), '']] as [string, number, string][]).map(([label, value, tone]) =>
          <div key={label}><dt>{label}</dt><dd className={value ? tone : ''}>{value}</dd></div>)}</dl></section>
      <section className="activity-panel activity-attention" aria-labelledby="activity-attention-title">
        <div className="activity-panel-head"><h3 id="activity-attention-title" className="cap">Needs attention{attention.length ? ` · ${attention.length}` : ''}</h3>
          {unacked.length > 1 && <button type="button" className="secondary activity-ack-all" disabled={!!acking} onClick={acknowledgeAll}>
            {unacked.length === 2 ? 'Acknowledge both' : `Acknowledge all ${unacked.length}`}</button>}</div>
        {attention.length ? <ul>{attention.map(lane => <li key={key(lane)} className="activity-card">
          <span className={'num activity-tag ' + (lane.state === 'failed' ? 'activity-fail' : 'activity-lost')}>{lane.state === 'failed' ? 'FAIL' : 'LOST'}</span>
          <div><p><strong>{botName(lane)}</strong> · <button type="button" className="activity-link" onClick={() => openPerson(lane.owner)}>{nameOf(lane.owner)}</button></p>
            <p className="muted small num">{lane.state === 'failed' ? `${lastFailure(lane) || 'The run failed; the host recorded no reason.'}${lane.since ? ` · ${clock(lane.since, utc)}` : ''}`
              : `No signal since ${clock(lane.last_signal || lane.since, utc)} · the run is still open`}</p>
            {lane.state === 'failed' && <button type="button" className="secondary" disabled={acking === key(lane)} onClick={() => acknowledge(lane)}>Acknowledge</button>}</div></li>)}</ul>
          : <p className="muted small">Nothing needs attention.</p>}</section>
      <section className="activity-panel activity-sources-panel" aria-label="Where the data comes from"><h3 className="cap">Where the data comes from</h3>
        <dl className="small">
          <div><dt>Agents, tools</dt><dd>every 0.5 s while an agent runs · 3 s when idle</dd></div>
          <div><dt>History</dt><dd>every 30 s, up to the company's reach</dd></div>
          <div><dt>Tokens, cost</dt><dd>{slotText('activity.cost-source', 'the usage record of each model call, at the company\'s rate')}</dd></div>
          <div><dt>Presence</dt><dd>newest sign-in, at most every 5 min · no history</dd></div>
          <div><dt>Routines</dt><dd>on change</dd></div>
          <div><dt>Failures</dt><dd>the platform's fixed text, never model or tool output</dd></div></dl>
        <p className="muted small">Never shown: messages, tool arguments, results, files, or screens.</p></section>
    </aside>}
    </div>
    {phone && <p className="muted small activity-phone-note">The lanes, the table and history need a wider screen. Metadata only.</p>}
    <details className="activity-rules"><summary>How states are decided</summary>
      <dl>{Object.entries(bots?.rules || {}).map(([state, rule]) => <div key={state}><dt>{BOT_LABEL[state]}</dt><dd>{rule}</dd></div>)}
        {Object.entries(people?.rules || {}).map(([state, rule]) => <div key={state}><dt>{PERSON_LABEL[state]}</dt><dd>{rule}</dd></div>)}</dl></details>
    {phone && <details className="activity-sources"><summary>Where the data comes from</summary>
      <ul><li>Agents and tools: every 0.5 s while an agent runs, and every 3 s when none does.</li>
        <li>Presence: each person's newest sign-in, refreshed at most every 5 min.</li>
        <li>Tokens and cost: {slotText('activity.cost-source-range', 'from the usage record of each model call in the same range, at the company\'s rate.')}</li>
        <li>Failure text: the platform's own fixed explanation for each failure code, never model or tool output.</li>
        <li>Routines: when they change. A longer range reaches back as far as the company's setting allows; each state still describes the last hour.</li>
        <li>Shown: presence, each agent's state, tool names, run times, tokens, cost, and model. Never shown: messages, tool arguments, results, files, or screens.</li></ul></details>}
    {/* Why the viewer sees the page. An Activity read records nothing (ADR 0178), so it does not say that views are recorded. */}
    {!phone && <p className="muted small activity-footer">You see this page because you have the Activity viewer role. Metadata only.</p>}
  </div>;
}

export function mountActivityView(root: HTMLElement, read: Read, stream: Stream) {
  const view = createRoot(root);
  view.render(<ActivityView read={read} stream={stream}/>);
  return {clear: () => view.unmount()};
}
