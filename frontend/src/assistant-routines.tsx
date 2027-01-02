// The routines of a built-in assistant, such as the Admin assistant.
// A routine is a saved question that the assistant answers on a schedule, for the person who saved it.
// The server runs each routine in the control plane with only read tools, and alerts its owner when it is ready.
// The owner (2026-10-23): the routines appear in the bot panel's Routines view, drawn by the shared routine UI
// (routine-ui.tsx and routine-edit.tsx) as a bot's routines are. This file is the adapter: it maps the server's
// listing to the shared item and editor, and offers only the schedule kinds that the server accepts. A routine's
// results open in the main column, in place of the conversation. All text here is fixed or comes from the server;
// the server checks every value again.
import {useEffect, useRef, useState} from 'react';
import {createPortal} from 'react-dom';
import {Answer} from './turn';
import {pageCsrf as csrf} from './client';
import {Said, YOU} from './speaker';
import {messageText} from './text';
import {showAbout, usePanelHost, type AssistantKind} from './assistant-about';
import {blankForm, RoutineEditor, type EditorAnswer, type RoutineForm, type ScheduleKind} from './routine-edit';
import {deleteQuestion, RoutineFailure, RoutineItem, RoutineNote, RoutineSection} from './routine-ui';
// docs/editions.md: an extension's `routine.note` entries may narrow the schedule kinds and the adding of routines, and add
// notes at the places `limit` and `message`.
import {Slot, slotText, useSlot} from './slots';

type Frequency = 'daily' | 'weekly' | 'monthly';
type Schedule = {frequency: Frequency; days?: number[]; month_day?: number | null; time: string; time_zone?: string};
type Routine = {id: string; name: string; prompt: string; revision: number; schedule: Required<Schedule>;
  schedule_text: string; next_run_at: string | null; last_run_at: string | null; last_status: string | null;
  status_text: string | null; paused: boolean; pause_text: string | null; running: boolean; queued: boolean};
type Starter = {label: string; name: string; prompt: string; schedule: Schedule};
export type Listing = {routines: Routine[]; starters: Starter[]; time_zone: string;
  cost: {estimate_micro_usd: number | null; max_steps: number};
  limits: {name: number; prompt: number; routines: number}};
type Result = {routine: Routine; messages: {role: 'user' | 'assistant'; text: string; at?: string}[];
  runs: {at: string; status: string; status_text: string | null; index: number}[]};

// The owner (2026-10-23): a routine draft that an assistant suggested in a conversation. The server checked it
// with the form's rules and saved nothing; the person saves it with the routine editor, through `create`.
export type SuggestedRoutine = {id: string; after: number; name: string; prompt: string; saved?: boolean;
  schedule: {frequency: Frequency; days: number[]; month_day: number | null; time: string; time_zone: string};
  schedule_text: string};
/** A draft to fill the editor with: `save` focuses Save routine, `edit` the name. A new `key` fills it again. */
export type Prefill = {draft: SuggestedRoutine; focus: 'save' | 'edit'; key: number};

const when = (value: string | null) => value
  ? new Date(value).toLocaleString(undefined, {dateStyle: 'medium', timeStyle: 'short'}) : null;

/** The estimate in plain words, from the server's estimate for the company model. */
export function costNote(cost: Listing['cost'] | undefined) {
  // docs/editions.md: an extension's slot text can name more about the cost of a run.
  const base = slotText('routine.run-cost', 'Each run uses the company model.');
  if (!cost) return base;
  const steps = ` A run takes at most ${cost.max_steps} steps.`;
  if (cost.estimate_micro_usd === null) return `${base}${steps} The cost depends on the company model.`;
  const dollars = cost.estimate_micro_usd / 1_000_000;
  const shown = dollars < 0.01 ? 'less than $0.01' : `about $${dollars.toFixed(2)}`;
  return `${base} A typical run costs ${shown} (an estimate); a long run can cost more.${steps}`;
}

/** The Routines part of the About view: what the short line in the Routines view leaves out. */
export function routinesAbout(cost: Listing['cost'] | undefined) {
  return ['A routine asks the assistant a saved question on a schedule and alerts you when the answer is ready.',
    'Only you see your routines. A routine only reads: it never prepares or makes a change.', costNote(cost)];
}

type Limit = {kinds?: (listing: Listing) => ScheduleKind[] | null; allowed?: (listing: Listing) => boolean};
const limits = () => useSlot('routine.note').map(entry => (entry.data ?? {}) as Limit);

/** The schedule kinds that the server accepts; an extension's limit can narrow them. */
function kindsFor(listing: Listing): ScheduleKind[] {
  return limits().map(limit => limit.kinds?.(listing) ?? null).find(Boolean) ?? ['daily', 'days', 'monthly'];
}

/** A saved schedule as the shared editor shows it. */
function scheduleForm(listing: Listing, value: {name: string; prompt: string; schedule: Schedule}): RoutineForm {
  const {frequency, days, month_day: monthDay, time, time_zone: zone} = value.schedule;
  const kind: ScheduleKind = frequency === 'daily' ? 'daily' : frequency === 'monthly' ? 'monthly'
    : kindsFor(listing).includes('weekly') ? 'weekly' : 'days';
  return blankForm(zone || listing.time_zone, {name: value.name, prompt: value.prompt, kind, days: days?.length ? days : [0],
    start: time, monthDay: String(monthDay || 1)});
}

/** The schedule the server accepts, from the shared editor's form. */
function schedule(form: RoutineForm): Schedule {
  const frequency: Frequency = form.kind === 'daily' ? 'daily' : form.kind === 'monthly' ? 'monthly' : 'weekly';
  const value: Schedule = {frequency, time: form.start, time_zone: form.zone};
  if (frequency === 'weekly') value.days = [...form.days].sort((a, b) => a - b);
  if (frequency === 'monthly') value.month_day = Number(form.monthDay);
  return value;
}

/** The card of a suggested routine in the conversation. Nothing is saved until the person saves the form. */
export function RoutineDraftCard({draft, busy, onOpen}: {draft: SuggestedRoutine; busy: boolean; onOpen: (focus: 'save' | 'edit') => void}) {
  const when = draft.schedule_text.replace(/^./, first => first.toLowerCase());
  return <section className={'app-approval-card compact admin-proposal-card routine-draft-card' + (draft.saved ? ' done' : '')}
    aria-label={`Suggested routine: ${draft.name}`}>
    <div className="admin-proposal-text">
      <p className="eyebrow">SUGGESTED ROUTINE</p>
      <p><strong>Save as routine: {draft.name}</strong> · <span className="routine-draft-when">{when}</span></p>
      <p className="muted small routine-draft-prompt">{draft.prompt}</p>
      <p className="muted small">{draft.saved ? 'You saved a routine with this name and question.'
        : 'Nothing is saved yet. Save it in Routines, where you can change it first.'}</p>
    </div>
    <div className="app-actions">
      <button type="button" disabled={busy} onClick={() => onOpen('save')}>Save routine</button>
      <button type="button" className="secondary" disabled={busy} onClick={() => onOpen('edit')}>Edit</button>
    </div>
  </section>;
}

/** One routine's runs, in the main column in place of the conversation, as a bot routine's runs are in its conversation. */
export function RoutineResults({api, assistant, id, name, onBack}: {api: string; assistant: AssistantKind; id: string;
    name: string; onBack: () => void}) {
  const [result, setResult] = useState<Result | null>(null), [error, setError] = useState('');
  useEffect(() => {
    let live = true;
    setResult(null); setError('');
    fetch(`${api}${id}/`, {credentials: 'same-origin'}).then(async response => {
      if (!response.ok) throw new Error();
      const loaded = await response.json() as Result;
      if (live) setResult(loaded);
    }).catch(() => { if (live) setError('That routine was not found.'); });
    return () => { live = false; };
  }, [api, id]);
  const starts = new Map((result?.runs || []).map(run => [run.index, run]));
  return <section className="routine-results thread" id={`${assistant}-routine-results`}
    aria-label={result ? `Results of ${result.routine.name}` : 'Routine results'}>
    <div className="routine-results-head"><h3>{result?.routine.name || 'Routine results'}</h3>
      <button type="button" className="secondary small" onClick={onBack}>Back to conversation</button></div>
    {error && <p className="error" role="alert">{error}</p>}
    {!result && !error && <p className="muted small" role="status">Loading…</p>}
    {result && !result.messages.length && <p className="muted">This routine has not run yet.</p>}
    {result?.messages.map((message, index) => <div key={index}>
      {starts.has(index) && <p className="routine-run-head small">Run on {when(starts.get(index)!.at)}
        {starts.get(index)!.status_text ? ` · ${starts.get(index)!.status_text}` : ''}</p>}
      {/* A run's question is the routine's own; the person saved it, so it reads as theirs. */}
      <Said who={message.role === 'user' ? YOU : name} at={message.at} person={message.role === 'user'} className="chat-turn">
        {message.role === 'user' ? <p className="chat-user">{messageText(message.text)}</p> : <>
          {message.text && <Answer text={message.text} unverified={false}/>}
          <Slot name="routine.note" props={{place: 'message', message}}/>
        </>}
      </Said></div>)}
  </section>;
}

type Editing = {key: string; form: RoutineForm; revision?: number; focus: 'name' | 'save'; focusKey: number};

/** One assistant's routines in the bot panel's Routines view. `api` is the assistant's routines API.
 * `target` is the assistant bot's Routines view (owner, 2026-11-25), in place of the assistant page's panel;
 * that view has no About section, so `about` is left out there. */
export function AssistantRoutines({api, assistant, open, about, target, prefill, onQuickAdd, onAskEdit, onResults, onSaved, onListing}: {api: string;
    assistant: AssistantKind; open: boolean; about?: string; target?: HTMLElement | null; prefill?: Prefill | null;
    onQuickAdd?: (sentence: string) => Promise<boolean> | boolean;
    onAskEdit?: (routine: {name: string; schedule_text: string}) => void;
    onResults: (id: string) => void; onSaved?: () => void; onListing?: (listing: Listing) => void}) {
  const panelHost = usePanelHost(open && target === undefined, 'routines');
  const host = target === undefined ? panelHost : open ? target : null;
  const [listing, setListing] = useState<Listing | null>(null);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const load = async () => {
    const response = await fetch(api, {credentials: 'same-origin'});
    if (!response.ok) throw new Error();
    const loaded = await response.json() as Listing;
    // A listing without its lists is refused here: drawn, it would end the assistant bot's view and its relay.
    if (!Array.isArray(loaded?.routines) || !Array.isArray(loaded.starters)) throw new Error();
    setListing(loaded); onListing?.(loaded);
  };
  useEffect(() => { if (open) load().catch(() => setError('Routines could not be loaded. Try refreshing.')); }, [api, open]);
  // The owner (2026-10-23): a suggested routine fills the editor once the listing gives the person's zone.
  const filled = useRef<number | null>(null);
  useEffect(() => {
    if (!prefill || !listing || filled.current === prefill.key) return;
    filled.current = prefill.key;
    setError(''); setNotice('');
    setEditing({key: 'new', form: scheduleForm(listing, prefill.draft), focus: prefill.focus === 'save' ? 'save' : 'name',
      focusKey: prefill.key});
  }, [prefill, listing]);

  /** One change through the routines API; a refusal is the server's plain text. */
  const post = async (body: object) => {
    setError(''); setNotice('');
    const response = await fetch(api, {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf()}, body: JSON.stringify(body)});
    const answer = await response.json().catch(() => ({}));
    if (!response.ok) throw new RoutineFailure(answer.error || 'That did not work. Try again.');
    return answer;
  };
  const change = async (body: object, done: string) => {
    await post(body);
    setNotice(done);
    await load().catch(() => {});
  };
  const submit = async (form: RoutineForm, target: Editing): Promise<EditorAnswer> => {
    const body = {name: form.name, prompt: form.prompt, schedule: schedule(form)};
    try {
      if (target.key === 'new') await change({action: 'create', ...body}, 'Routine saved. It runs at its next time.');
      else await change({action: 'edit', routine: target.key, revision: target.revision, ...body}, 'Routine saved.');
    } catch (problem) {
      return problem instanceof RoutineFailure ? {refused: problem.message, field: null} : {problem: 'The routine was not saved. Try again.'};
    }
    onSaved?.();
    return {saved: true};
  };
  if (!host) return null;
  const full = Boolean(listing && listing.routines.length >= listing.limits.routines);
  const canCreate = Boolean(listing && limits().every(limit => limit.allowed?.(listing) ?? true) && !full);
  const startNew = (form: RoutineForm) => { setError(''); setNotice(''); setEditing({key: 'new', form, focus: 'name', focusKey: Date.now()}); };
  const editor = (target: Editing, title: string) => listing && <RoutineEditor key={`${target.key}:${target.focusKey}`}
    title={title} initial={target.form} kinds={kindsFor(listing)} nameRequired nameLimit={listing.limits.name}
    promptLimit={listing.limits.prompt} focus={target.focus} focusKey={target.focusKey}
    duplicate={name => listing.routines.some(other => other.id !== target.key && other.name.trim().toLocaleLowerCase() === name.toLocaleLowerCase())
      ? 'Another of your routines has this name.' : ''}
    hint={form => form.kind === 'monthly' && Number(form.monthDay) > 28
      ? <p className="muted small">In a shorter month, it runs on the last day.</p> : null}
    footnote={<p className="muted small routine-cost">{costNote(listing.cost)}</p>}
    submitLabel={target.key === 'new' ? 'Save routine' : 'Save changes'}
    submit={form => submit(form, target)} close={() => setEditing(null)}/>;
  return createPortal(<div className="assistant-routines" id={`${assistant}-routines`}>
    <RoutineSection listId={`${assistant}-routine-list`}
      add={canCreate ? {id: `${assistant}-add-routine`, label: 'Add a routine', title: 'New routine', disabled: editing?.key === 'new',
        onClick: () => startNew(blankForm(listing!.time_zone, {kind: kindsFor(listing!).includes('days') ? 'days' : kindsFor(listing!)[0], days: [0], start: '08:00'}))} : undefined}
      quickAdd={canCreate && onQuickAdd ? {disabled: editing?.key === 'new', onSubmit: onQuickAdd} : undefined}
      note={<><RoutineNote more={about ? {controls: about, open: () => showAbout(about)} : undefined}>Runs read-only on a schedule; uses the company model.</RoutineNote>
        <Slot name="routine.note" props={{place: 'limit', listing}}/></>}
      status={<>{error && <p className="error" role="alert">{error}</p>}
        {notice && <p className="muted small" role="status">{notice}</p>}
        {editing?.key === 'new' && editor(editing, 'New routine')}</>}
      empty={!listing ? (error ? 'Routines are not available.' : 'Loading routines…')
        : !listing.routines.length ? (canCreate ? 'No routines yet. Add one with +, or start from a suggestion below.' : 'No routines yet.') : undefined}>
      {listing?.routines.map(routine => <RoutineItem key={routine.id} id={routine.id} label={routine.name} prompt={routine.prompt}
        when={routine.schedule_text} paused={routine.paused}
        lines={[routine.paused ? null : routine.running ? 'Running now.' : routine.queued ? 'Runs in a moment.'
            : `Next run: ${when(routine.next_run_at) || 'not planned'}`,
          routine.last_run_at ? `Last run: ${when(routine.last_run_at)}${routine.status_text ? ` · ${routine.status_text}` : ''}` : null]}
        notes={routine.paused && <p className="routine-paused" role="status">Paused. {routine.pause_text || ''}</p>}
        results={() => onResults(routine.id)}
        run={{start: () => change({action: 'run_now', routine: routine.id}, 'It runs in a moment. You get an alert when it is ready.'),
          disabled: routine.paused || routine.running || routine.queued}}
        pause={paused => change({action: paused ? 'pause' : 'resume', routine: routine.id}, paused ? 'Routine paused.' : 'Routine resumed.')}
        edit={{editing: editing?.key === routine.id, open: () => { setError(''); setNotice('');
          setEditing({key: routine.id, revision: routine.revision, form: scheduleForm(listing, routine), focus: 'name', focusKey: Date.now()}); },
          editor: editing?.key === routine.id && editor(editing, `Edit routine: ${routine.name}`)}}
        askEdit={onAskEdit ? () => onAskEdit(routine) : undefined}
        remove={{run: () => change({action: 'delete', routine: routine.id}, 'Routine deleted.'),
          question: deleteQuestion(routine.name, 'Its results stay until they expire.')}}/>)}
    </RoutineSection>
    {listing && canCreate && editing?.key !== 'new' && listing.starters.length > 0 && <div className="assistant-starters routine-starters" role="group" aria-label="Starter routines">
      {listing.starters.map(starter => <button key={starter.label} type="button" className="chip assistant-starter"
        onClick={() => startNew(scheduleForm(listing, {name: starter.name, prompt: starter.prompt,
          schedule: {...starter.schedule, time_zone: listing.time_zone}}))}>{starter.label}</button>)}</div>}
    {full && <p className="muted small">You have the most routines allowed here. Delete one to add another.</p>}
  </div>, host);
}

// The hash the page loaded with, before the router rewrites it; a link opens its routine once.
let loadedHash = typeof location === 'undefined' ? '' : location.hash;
export function firstHash(assistant: AssistantKind) {
  if (!linkedRoutine(assistant, loadedHash) && !linkedAssistant(assistant, loadedHash)) return '';
  const hash = loadedHash; loadedHash = ''; return hash;
}

/** Whether a link opens this assistant's conversation, from `#assistant=<kind>`, such as the
 * return from a sign-in that a proposal card asked for (ADR 0155 amendment "Inline confirmation"). */
export function linkedAssistant(assistant: AssistantKind, hash = location.hash) {
  return new URLSearchParams(hash.replace(/^#/, '')).get('assistant') === assistant;
}

/** The routine a link opens, from `#assistant=<kind>&routine=<id>`; null otherwise. */
export function linkedRoutine(assistant: AssistantKind, hash = location.hash): string | null {
  const values = new URLSearchParams(hash.replace(/^#/, ''));
  const routine = values.get('routine');
  return values.get('assistant') === assistant && routine && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(routine)
    ? routine : null;
}
