import {createRoot} from 'react-dom/client';
import {useEffect, useState} from 'react';
import {RoutineEditForm, type RoutineEditResult, type RoutineSpec} from './routine-edit';
import {deleteQuestion, RoutineItem, RoutineSection} from './routine-ui';
import {Slot} from './slots';
import type {RoomDecision, Routine} from './routine-types';
export type {RoomDecision, Routine, RoutineRoom} from './routine-types';
    function whenText(item: Routine) {
        // "Daily at 6:00 AM", "Every Monday at 9:00 AM", "Every 30 min", or the date,
        // in the zone the schedule was made in (ADR 0071) so a travelling viewer
        // sees the hour it will actually fire at; the browser's zone otherwise.
        const due = new Date(item.due), every = item.every_seconds;
        if (item.calendar && every) {
            const days = item.calendar.weekdays.join(',') === '0,1,2,3,4' ? 'Mon–Fri'
                : item.calendar.weekdays.map(day => ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'][day]).join(', ');
            const clock = (value: string) => {
                const [hour, minute] = value.split(':').map(Number);
                return new Date(2020, 0, 1, hour, minute).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
            };
            const interval = every % 3600 === 0 ? every === 3600 ? 'hour' : `${every / 3600} h`
                : `${Math.round(every / 60)} min`;
            const minutes = (value: string) => Number(value.slice(0, 2)) * 60 + Number(value.slice(3, 5));
            // A window holding one slot is one time a day: "Every weekday at 9:00" is stored
            // as 09:00 to 09:05 every hour, and read "9:00 AM–9:05 AM, every hour" (2026-10-11).
            if (minutes(item.calendar.end_local) - minutes(item.calendar.start_local) < every / 60)
                return `${days} at ${clock(item.calendar.start_local)} (${item.calendar.timezone})`;
            return `${days}, ${clock(item.calendar.start_local)}–${clock(item.calendar.end_local)}, every ${interval} (${item.calendar.timezone})`;
        }
        let zoneOptions: Intl.DateTimeFormatOptions = {};
        if (item.timezone) { try { new Intl.DateTimeFormat([], {timeZone: item.timezone}); zoneOptions = {timeZone: item.timezone}; } catch (_) { zoneOptions = {}; } }
        const time = due.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit', ...zoneOptions});
        const here = !item.timezone || zoneOptions.timeZone === undefined || (() => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone === item.timezone; } catch (_) { return true; } })();
        const suffix = here ? '' : ` (${item.timezone})`;
        if (every === 86400) return `Daily at ${time}${suffix}`;
        if (every === 604800) return `Every ${due.toLocaleDateString([], {weekday: 'long', ...zoneOptions})} at ${time}${suffix}`;
        if (every) return every % 3600 === 0 ? `Every ${every / 3600} h` : `Every ${Math.round(every / 60)} min`;
        return due.toLocaleDateString([], {weekday: 'short', month: 'short', day: 'numeric', ...zoneOptions}) + ' at ' + time + suffix;
    }
// A routine is called by its name, else by its task's first sentence.
export function routineLabel(item: {name?: string; prompt: string}) {
        const name = (item.name || '').trim();
        if (name) return name;
        const prompt = item.prompt;
        const first = prompt.trim().split(/\r?\n|[.!?]\s/)[0].replace(/\s+/g, ' ');
        const characters = Array.from(first);
        if (characters.length <= 48) return first || 'Routine';
        const prefix = characters.slice(0, 47).join('');
        const word = prefix.lastIndexOf(' ');
        return (word >= 24 ? prefix.slice(0, word) : prefix) + '…';
    }

const PAUSED: Record<string, string> = {
  'audience-changed': "The room's members changed since you approved it.",
  'owner-left': 'You are no longer in this room.',
};
// The owner sees exactly what runs, how often, where each answer goes and who
// reads it, and approves once; Decline or Cancel ends the routine.
export function RoutineRoomApproval({item, approve, cancel, full = true}: {item: Routine; approve: RoomDecision;
    cancel?: (id: string) => Promise<unknown>; full?: boolean}) {
  const room = item.room!;
  const [busy, setBusy] = useState(false), [note, setNote] = useState('');
  const act = async (work: () => Promise<unknown>) => {
    setBusy(true); setNote('');
    try {
      const result = await work() as {approved?: boolean} | undefined;
      if (result && result.approved === false) setNote("The room's members changed. Check who will see it, then approve again.");
    } catch { setNote('That was not saved. Try again.'); }
    finally { setBusy(false); }
  };
  const status = room.state === 'active' ? `Approved${room.posted_count ? ` · ${room.posted_count} posted` : ''}`
    : room.state === 'ended' ? 'Ended' : room.state === 'paused' ? 'Paused · waiting for your approval' : 'Waiting for your approval';
  return <div className={'routine-room-approval ' + room.state} role="group" aria-label={`Routine posting to ${room.name}`}>
    <p className="routine-room-head">{full && <>{item.name && <><strong className="routine-name">{item.name}</strong> · </>}<strong>{whenText(item)}</strong> · </>}posts to <strong>{room.name}</strong>
      <span className="muted"> · {status}</span></p>
    {full && <p className="routine-room-prompt">{item.prompt}</p>}
    {room.state === 'paused' && <p className="warning small">{PAUSED[room.reason || ''] || 'It waits for your approval.'}</p>}
    <p className="small">Each finished run posts its answer as your message, marked as shared from your agent.
      Everyone in {room.name} sees it: {room.members.join(', ') || 'no one'}.</p>
    {room.state !== 'active' && room.state !== 'ended' &&
      <p className="muted small">Nothing runs until you approve. If the room's members change, it pauses until you approve again.</p>}
    {room.state !== 'ended' && <div className="desktop-actions">
      {room.digest && <button type="button" disabled={busy} onClick={() => void act(() => approve(item.id, room.digest!))}>
        {room.state === 'paused' ? 'Approve again' : 'Approve'}</button>}
      {cancel && <button type="button" className="secondary" disabled={busy}
        onClick={() => void act(() => cancel(item.id))}>{room.state === 'approval' ? 'Decline' : 'Cancel routine'}</button>}
    </div>}
    {note && <p className="muted small" role="status">{note}</p>}
  </div>;
}
type RoutineRequest = (action: 'schedules' | 'schedule_room', values: Record<string, unknown>) => Promise<unknown>;
// The routine cards of one conversation that mount together share
// one schedules read; a card reads again on its own after its owner acts.
const mountReads = new WeakMap<RoutineRequest, Map<string, Promise<unknown>>>();
function sharedSchedules(request: RoutineRequest, conversation: string) {
  let reads = mountReads.get(request);
  if (!reads) { reads = new Map(); mountReads.set(request, reads); }
  let read = reads.get(conversation);
  if (!read) {
    const pending = reads;
    read = request('schedules', {conversation}).finally(() => pending.delete(conversation));
    reads.set(conversation, read);
  }
  return read;
}
// The same approval on the turn whose bot proposed the routine, read from the routine list.
export function RoutineRoomCard({conversation, schedule, request}: {conversation: string; schedule: string;
    request: RoutineRequest}) {
  const [item, setItem] = useState<Routine | null>(null), [ended, setEnded] = useState(false);
  const load = async (shared = false) => {
    try {
      const items = await (shared ? sharedSchedules(request, conversation) : request('schedules', {conversation}));
      setItem(Array.isArray(items) ? items.find((value: Routine) => value.id === schedule) || null : null);
    } catch { setItem(null); }
  };
  useEffect(() => { void load(true); }, [conversation, schedule]);
  if (!item || !item.room) return ended ? <section className="app-approval-card compact" aria-label="Routine room">
    <p className="muted small">This routine was declined or canceled.</p></section> : null;
  return <section className="app-approval-card routine-room-card" aria-label="Routine room">
    <RoutineRoomApproval item={item} approve={async (id, digest) => {
      const result = await request('schedule_room', {conversation, schedule: id, decision: 'approve', digest}) as {approved?: boolean};
      await load();
      return result;
    }} cancel={async id => {
      await request('schedule_room', {conversation, schedule: id, decision: 'cancel'});
      setEnded(true);
      await load();
    }}/></section>;
}

// ADR 0131, amendment (2026-10-24): a run that stops at its limits is not
// continued by itself; the owner gets one alert and can press Continue.
const PAUSED_RUN_NOTE = 'If a run stops at its time or step limit, you get an alert. Open the conversation and press Continue to finish it.';
const PROBLEM_LABEL: Record<string, string> = {
  missing_input: 'missing input',
  credential_or_permission: 'credential or permission',
  tool_failure: 'tool failure',
  environment: 'environment',
  ambiguous_task: 'ambiguous task',
};
function problemText(problem: NonNullable<Routine['problem']>) {
  const count = Math.max(1, Math.floor(problem.count || 1));
  const labels = Array.from(new Set(
    (Array.isArray(problem.categories) ? problem.categories : [])
      .map(category => PROBLEM_LABEL[category] || 'reported issue')
  ));
  const detail = labels.length ? ` (${labels.join(', ')})` : '';
  const what = count === 1 ? 'a problem' : `${count} problems`;
  const when = problem.at ? ` on ${shortTime(problem.at)}` : '';
  return `Last run reported ${what}${detail}${when}. Open the conversation for details.`;
}
const shortTime = (value: string) => new Date(value).toLocaleString(undefined, {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'});
/** The next run in the zone the schedule line names, so both lines read the same clock (ADR 0071). */
function nextRunText(item: Routine) {
  const zone = item.calendar?.timezone || item.timezone;
  try { return new Date(item.due).toLocaleString(undefined, {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
    ...(zone ? {timeZone: zone} : {})}); }
  catch (_) { return shortTime(item.due); }
}
type RoutineEdit = {preview: (id: string, spec: RoutineSpec, timezone: string) => Promise<RoutineEditResult>;
  save: (id: string, revision: number, spec: RoutineSpec, timezone: string) => Promise<RoutineEditResult>};
// The owner (2026-10-23): a bot routine is drawn by the shared routine item (routine-ui.tsx), as an assistant's is.
function RoutineRow({item, cancel, room, pause, run, edit, askEdit, others = []}: {item: Routine; cancel: (id: string) => Promise<void>;
    room: RoomDecision; pause: (id: string, paused: boolean) => Promise<void>;
    run?: (id: string) => Promise<void>; edit?: RoutineEdit; askEdit?: () => void; others?: string[]}) {
  const [editing, setEditing] = useState(false);
  const label = routineLabel(item);
  return <RoutineItem id={item.id} label={label} prompt={item.prompt} when={whenText(item)} paused={Boolean(item.paused)}
    lines={!item.paused && (!item.stopped || item.stopped.reason === 'computer-not-started')
      ? item.run_now ? ['Runs in a moment.'] : item.every_seconds ? [`Next run: ${nextRunText(item)}`] : [] : []}
    details={<p className="routine-paused-note">{PAUSED_RUN_NOTE}</p>}
    extra={item.room && <RoutineRoomApproval item={item} approve={room} full={false}/>}
    notes={<>{/* An extension's note of runs that stopped for a reason of its own. */}
    {item.stopped && item.stopped.reason !== 'computer-not-started'
      && <Slot name="routine.note" props={{place: 'stopped', reason: item.stopped.reason, at: item.stopped.at}}/>}
    {/* The routine waits longer after each run whose computer did not start, up to an hour. */}
    {item.stopped?.reason === 'computer-not-started' && <p className="routine-stopped" role="status">Its runs have not started since {
      new Date(item.stopped.at).toLocaleString(undefined, {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'})
    } because your computer did not start. It waits longer before each new try, up to an hour. If this continues, open Manage computer and reset the computer.</p>}
    {item.problem && item.problem.count > 0 && <p className="routine-problem" role="status">{problemText(item.problem)}</p>}
    {item.nothing_to_report && !item.problem && <p className="routine-quiet muted" role="status">The last run completed with nothing to report.</p>}
    {item.paused && <p className="routine-paused" role="status">You paused it on {shortTime(item.paused)}. It does not run until you resume it; times it missed are skipped.</p>}</>}
    run={run ? {start: () => run(item.id),
      disabled: Boolean(item.run_now) || Boolean(item.paused)
        || Boolean(item.stopped && item.stopped.reason !== 'computer-not-started')
        || (Boolean(item.room) && item.room!.state !== 'active')} : undefined}
    // Pausing is undone by Resume, so it asks nothing; missed times are skipped, not run later.
    pause={item.every_seconds ? paused => pause(item.id, paused) : undefined}
    edit={edit && {editing, open: () => setEditing(true), editor: <RoutineEditForm item={item} describe={whenText}
      close={() => setEditing(false)} others={others}
      preview={(spec, timezone) => edit.preview(item.id, spec, timezone)}
      save={(revision, spec, timezone) => edit.save(item.id, revision, spec, timezone)}/>}}
    askEdit={askEdit}
    remove={{run: () => cancel(item.id), question: deleteQuestion(label)}}/>;
}
export function mountRoutines(container: HTMLElement, actions: {cancel: (conversation: string, id: string) => Promise<void>; add: () => void;
  quickAdd?: (conversation: string, sentence: string) => Promise<boolean> | boolean;
  askEdit?: (conversation: string, item: Routine, label: string, when: string) => void;
  pause?: (conversation: string, id: string, paused: boolean) => Promise<void>;
  run?: (conversation: string, id: string) => Promise<void>;
  room?: (conversation: string, id: string, digest: string) => Promise<{approved?: boolean}>;
  // The owner previews and saves an edit of a routine.
  preview?: (conversation: string, id: string, spec: RoutineSpec, timezone: string) => Promise<RoutineEditResult>;
  edit?: (conversation: string, id: string, revision: number, spec: RoutineSpec, timezone: string) => Promise<RoutineEditResult>}) {
  const root = createRoot(container);
  // + does not open a form: a routine is made by asking the bot, so say so where
  // the click lands (GUI sweep, 2026-10-11).
  let started = '', last: [string, Routine[] | null, string] = ['', null, ''];
  const add = () => { started = last[0]; actions.add(); view.update(...last); };
  const view = {update(conversation: string, items: Routine[] | null, error = '') {
    last = [conversation, items, error];
    root.render(<div key={conversation}><RoutineSection listId="chat-schedule-list"
      add={{id: 'add-routine', label: 'Add a routine', title: 'Ask the agent for a routine', disabled: !conversation, onClick: add}}
      quickAdd={actions.quickAdd ? {disabled: !conversation, onSubmit: sentence => actions.quickAdd!(conversation, sentence)} : undefined}
      status={<>{started === conversation && conversation && <p className="muted routine-hint" role="status">Routines are made by asking the agent. Finish the request in the message box and send it.</p>}
        {error && <p role="status">{error}</p>}</>}
      empty={items === null ? (conversation ? 'Loading routines…' : 'Open a conversation to see its routines.')
        : items.length === 0 ? 'No routines yet. Ask the agent to do something later or regularly and it appears here.' : undefined}>
      {(items || []).map(item => <RoutineRow key={item.id} item={item} cancel={id => actions.cancel(conversation, id)}
        others={items!.filter(other => other.id !== item.id && other.name).map(other => other.name!)}
        room={(id, digest) => actions.room ? actions.room(conversation, id, digest) : Promise.reject(new Error('unavailable'))}
        pause={(id, paused) => actions.pause ? actions.pause(conversation, id, paused) : Promise.reject(new Error('unavailable'))}
        run={actions.run ? id => actions.run!(conversation, id) : undefined}
        askEdit={actions.askEdit ? () => actions.askEdit!(conversation, item, routineLabel(item), whenText(item)) : undefined}
        edit={actions.edit && actions.preview ? {preview: (id, spec, zone) => actions.preview!(conversation, id, spec, zone),
          save: (id, revision, spec, zone) => actions.edit!(conversation, id, revision, spec, zone)} : undefined}/>)}
      </RoutineSection></div>);
  }};
  return view;
}
