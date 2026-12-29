/* ADR 0316 section 5: the event triggers of the open conversation's agent, under its routines. The member makes a
 * trigger here, which approves its instruction and limits. The content service checks every value and decides what an
 * event may do; this page decides nothing. The secret is in one answer only, and this page keeps it only while it shows
 * it. */
import {useId, useRef, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {ConfirmButton} from './confirm';
import {CopyButton} from './copy-button';
import {useNoPrice} from './goals';
import type {Job} from './jobs';
import {useServiceUnavailable} from './service-health';
import {plural} from './text';
import {savedStamp} from './time';

export type EventTrigger = {
  id: string;
  /** Null when the stored text cannot be read. */
  name: string | null;
  instruction: string | null;
  types: string[];
  runs_per_hour: number;
  spend_micros: number;
  state: 'active' | 'paused';
  reason: string | null;
  /** Its authority is in place, so it takes events. */
  ready: boolean;
  /** Seconds since 1970. */
  approved_until: number;
  /** The latest delivery with a valid signature, and what came of it. */
  last: {received: number; state: 'waiting' | 'filtered' | 'started' | 'over-limit' | 'missed' | 'dropped'; joined: number;
    job: Job['state'] | null; outcome: string | null; detail: string | null} | null;
};
type Act = (conversation: string, action: 'event_trigger_create' | 'event_trigger_pause' | 'event_trigger_delete',
  values: Record<string, unknown>) => Promise<Record<string, unknown>>;
type Made = {id: string; secret: string};

// The host's bounds; the form stops at the same values and the host checks them again.
const RUNS = {most: 60, usual: 10}, SPEND = {most: 20, usual: 1}, NAME_LIMIT = 60, APPROVAL_DAYS = 30;
const money = (dollars: number) => `$${dollars.toFixed(2)}`;

const PAUSED: Record<string, string> = {'paused-by-member': 'Paused by you', 'approval-ended': `Paused: your approval ended after ${APPROVAL_DAYS} days`,
  'agent-unavailable': 'Paused: the agent was suspended'};
const STATES: Record<Job['state'], string> = {pending: 'its run waits to start', queued: 'its run waits to start', running: 'its run is active',
  resume_pending: 'its run continues soon', finished: 'its run finished', failed: 'its run failed', stopped: 'its run was stopped',
  expired: 'its run was out of time'};
const DROPPED: Record<string, string> = {waiting: 'waits for more events', filtered: 'not a type that you chose, so nothing ran',
  'over-limit': 'not run, because the limit for an hour was reached', missed: 'not run, because it could not start within an hour',
  dropped: 'not run, because the trigger was paused'};

function stateText(item: EventTrigger) {
  if (item.state === 'paused') return PAUSED[item.reason || ''] || 'Paused';
  return item.ready ? `On until ${savedStamp(item.approved_until * 1000)}` : 'Starts in a few seconds';
}

function lastText({last}: EventTrigger) {
  if (!last) return 'No event yet';
  const joined = last.joined ? ` with ${plural(last.joined, 'earlier event')}` : '';
  return `Last event ${savedStamp(last.received * 1000)}${joined}: ${last.state === 'started' ? (last.job ? STATES[last.job] : 'a run started') : DROPPED[last.state] || last.state}`;
}

const mostText = (runs: number, spend: number) => `Up to ${plural(runs, 'run')} an hour · up to ${money(spend)} a run`;

function TriggerItem({item, act}: {item: EventTrigger; act: (action: Parameters<Act>[1], values: Record<string, unknown>) => Promise<unknown>}) {
  const [busy, setBusy] = useState(false), [note, setNote] = useState(''), offline = useServiceUnavailable();
  const label = item.name || 'Event trigger', paused = item.state === 'paused';
  const run = async (action: Parameters<Act>[1], values: Record<string, unknown>) => {
    setBusy(true); setNote('');
    try { await act(action, values); }
    catch { setNote('That was not saved. Try again.'); }
    finally { setBusy(false); }
  };
  const change = () => run('event_trigger_pause', {event_trigger: item.id, paused: !paused});
  return <li className={'chat-schedule routine-item event-trigger' + (paused ? ' paused' : '')} data-trigger={item.id}>
    <details className="prompt"><summary>{label}</summary>
      <p className="routine-instructions">{item.instruction || 'The stored text cannot be read. Delete this trigger and make a new one.'}</p></details>
    <span className="muted routine-when">{stateText(item)}</span>
    <span className="routine-line">{mostText(item.runs_per_hour, item.spend_micros / 1_000_000)}</span>
    {item.types.length > 0 && <span className="routine-line">Only: {item.types.join(', ')}</span>}
    <span className="routine-line">{lastText(item)}</span>
    {item.last?.detail && <p className="routine-problem">{item.last.detail}</p>}
    {note && <p className="routine-error" role="alert">{note}</p>}
    <div className="routine-buttons">
      {paused ? <ConfirmButton label="Resume" className="quiet" ariaLabel={`Resume event trigger: ${label}`} wait disabled={busy || offline}
        groupLabel="Confirm event trigger resume" confirm="Resume trigger" cancel="Not now"
        question={`Resume “${label}”? It can start runs again for ${APPROVAL_DAYS} days. ${mostText(item.runs_per_hour, item.spend_micros / 1_000_000)}.`}
        onConfirm={change}/>
        : <button type="button" className="quiet" disabled={busy || offline} aria-label={`Pause event trigger: ${label}`} onClick={() => void change()}>Pause</button>}
      <CopyButton className="quiet" text={address(item.id)} label="Copy address" ariaLabel={`Copy address of event trigger: ${label}`}/>
    </div>
    <ConfirmButton label={<span aria-hidden="true">×</span>} className="panel-remove-trigger routine-delete-trigger"
      ariaLabel={`Delete event trigger: ${label}`} title={`Delete event trigger: ${label}`} disabled={busy || offline} danger wait
      groupLabel="Confirm event trigger deletion" confirm="Delete trigger" cancel="Keep trigger"
      question={`Delete “${label}”? Its address and secret stop working, and a run that it started stops.`}
      onConfirm={() => run('event_trigger_delete', {event_trigger: item.id})}/>
  </li>;
}

const address = (id: string) => `${window.location.origin}/chat/hooks/${id}`;

/** The one place that shows the secret. */
function SecretNote({made, close}: {made: Made; close: () => void}) {
  return <div className="routine-edit event-secret" role="group" aria-label="Address and secret">
    <p><strong>Copy the secret now. It does not show again.</strong></p>
    {[['Address', address(made.id)], ['Secret', made.secret]].map(([label, value]) => <div key={label} className="event-secret-row">
      <span className="muted">{label}</span><code>{value}</code><CopyButton text={value} ariaLabel={`Copy ${label.toLowerCase()}`}/></div>)}
    <p className="muted">Put both in the service that sends the events. It must sign each event as Standard Webhooks describes, and it must be able to reach this address. Send webhook-id, webhook-timestamp, and webhook-signature headers with a JSON "type" field.</p>
    <div className="routine-edit-actions"><button type="button" onClick={close}>I copied the secret</button></div>
  </div>;
}

function TriggerForm({create, close}: {create: (trigger: Record<string, unknown>) => Promise<Record<string, unknown>>; close: (made?: Made) => void}) {
  const id = useId(), locked = useRef(false), noPrice = useNoPrice(true), offline = useServiceUnavailable();
  const [form, setForm] = useState({name: '', instruction: '', types: '', runs: String(RUNS.usual), spend: SPEND.usual.toFixed(2)});
  const [busy, setBusy] = useState(false), [problem, setProblem] = useState('');
  const set = (change: Partial<typeof form>) => { setForm(value => ({...value, ...change})); setProblem(''); };
  const runs = Number(form.runs), spend = Number(form.spend);
  const known = Number.isInteger(runs) && runs >= 1 && runs <= RUNS.most && spend > 0 && spend <= SPEND.most;
  const submit = async () => {
    if (locked.current || offline) return;
    locked.current = true; setBusy(true); setProblem('');
    try {
      const result = await create({name: form.name.trim(), instruction: form.instruction.trim(), types: form.types.split(/[\s,]+/).filter(Boolean),
        runs_per_hour: runs, spend_micros: Math.round(spend * 1_000_000)});
      if (typeof result?.id === 'string' && typeof result.secret === 'string') close({id: result.id, secret: result.secret});
      else setProblem(typeof result?.refused === 'string' ? result.refused : 'The trigger was not made. Try again.');
    } catch { setProblem('The answer did not arrive. Check the list before you try again.'); }
    finally { locked.current = false; setBusy(false); }
  };
  return <form className="routine-edit" aria-label="New event trigger" onSubmit={event => { event.preventDefault(); void submit(); }}
    onKeyDown={event => { if (event.key === 'Escape' && !busy) { event.preventDefault(); event.stopPropagation(); close(); } }}>
    <label htmlFor={`${id}-name`}>Name</label>
    <input id={`${id}-name`} type="text" value={form.name} maxLength={NAME_LIMIT} required autoFocus autoComplete="off"
      placeholder="For example, Failed builds" onChange={event => set({name: event.target.value})}/>
    <label htmlFor={`${id}-instruction`}>What the agent does with each event</label>
    <textarea id={`${id}-instruction`} value={form.instruction} rows={4} required
      placeholder="For example, find the cause and tell me what to change." onChange={event => set({instruction: event.target.value})}/>
    <label htmlFor={`${id}-types`}>Event types <span className="muted">(optional; all types if empty)</span></label>
    <input id={`${id}-types`} type="text" value={form.types} autoComplete="off" placeholder="build.failed, build.canceled"
      onChange={event => set({types: event.target.value})}/>
    <fieldset className="routine-edit-row"><legend>Limits</legend>
      <label>Runs an hour <input type="number" min={1} max={RUNS.most} step={1} required value={form.runs} onChange={event => set({runs: event.target.value})}/></label>
      <label>Dollars a run <input type="number" min={0.01} max={SPEND.most} step={0.01} required value={form.spend} onChange={event => set({spend: event.target.value})}/></label>
    </fieldset>
    <div className="routine-edit-summary">
      <p>{known ? `Events can start up to ${plural(runs, 'run')} an hour without asking you, for ${APPROVAL_DAYS} days: at most about ${money(runs * spend)} an hour.`
        : `Give 1 to ${RUNS.most} runs an hour, and up to ${money(SPEND.most)} a run.`}</p>
      {noPrice && <p>The model of this agent has no price, so the dollar limit will not stop a run. The number of runs still counts.</p>}
      <p className="muted">The text of an event comes from outside. The agent reads it as data, and it cannot approve anything. Events that arrive close together start one run.</p>
    </div>
    {problem && <p className="field-error" role="alert">{problem}</p>}
    <div className="routine-edit-actions">
      <button type="submit" disabled={busy || offline}>{busy ? 'Making…' : 'Make trigger'}</button>
      <button type="button" className="secondary" disabled={busy} onClick={() => close()}>Cancel</button>
    </div>
  </form>;
}

function EventTriggers({conversation, items, act}: {conversation: string; items: EventTrigger[]; act: Act}) {
  const [adding, setAdding] = useState(false), [made, setMade] = useState<Made | null>(null);
  const change = (action: Parameters<Act>[1], values: Record<string, unknown>) => act(conversation, action, values);
  return <section className="event-triggers" aria-label="Event triggers">
    <div className="section-row"><h3>Event triggers</h3>
      <button id="event-trigger-add-routine" type="button" className="icon" title="Make an event trigger" aria-label="Make an event trigger"
        disabled={adding || !!made} onClick={() => setAdding(true)}>+</button></div>
    {adding && <TriggerForm create={trigger => change('event_trigger_create', {trigger})}
      close={result => { setAdding(false); if (result) setMade(result); }}/>}
    {made && <SecretNote made={made} close={() => setMade(null)}/>}
    <ul id="chat-event-list" className="routine-list">{items.length === 0
      ? <li className="chat-schedule muted routine-empty">No event triggers yet. With one, another service can start this agent when something happens.</li>
      : items.map(item => <TriggerItem key={item.id} item={item} act={change}/>)}</ul>
  </section>;
}

export function mountEventTriggers(container: HTMLElement, actions: {act: Act}) {
  const root = createRoot(container);
  return {update(conversation: string, items: EventTrigger[] | null) {
    root.render(conversation && items ? <EventTriggers key={conversation} conversation={conversation} items={items} act={actions.act}/> : null);
  }};
}
