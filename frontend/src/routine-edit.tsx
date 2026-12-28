import {useEffect, useId, useRef, useState, type ReactNode} from 'react';
import {CheckSelect, checkSpec, runInterval} from './routine-check';
import type {Routine} from './routine-types';

// The owner (2026-10-23): one routine editor for bot routines (ADR 0042) and for the routines of
// the assistants. The schedule picker holds the kinds of both systems; each adapter
// offers only the kinds its backend accepts, and the backend checks every value again. A bot routine's host
// checks each change before Save (a preview); an assistant's server checks it at Save.
export type RoutineSpec = {prompt: string; name?: string; due?: string; every?: number; until?: string;
  calendar?: {weekdays: number[]; start_local: string; end_local: string; timezone: string};
  check?: {kind: string; max_seconds: number} | null};
export type RoutineEditResult = {saved?: boolean; routine?: Routine; conflict?: boolean; refused?: string;
  field?: string | null};
export type RoutinePreview = (spec: RoutineSpec, timezone: string) => Promise<RoutineEditResult>;
export type RoutineSave = (revision: number, spec: RoutineSpec, timezone: string) => Promise<RoutineEditResult>;

/** once, interval and days are bot schedules; daily, days, weekly (one day) and monthly are assistant schedules. */
export type ScheduleKind = 'once' | 'interval' | 'daily' | 'days' | 'weekly' | 'monthly';
type Unit = 60 | 3600 | 86400;
export type RoutineForm = {prompt: string; name: string; kind: ScheduleKind; at: string; count: string; unit: Unit;
  days: number[]; start: string; window: boolean; end: string; step: string; until: string; zone: string; monthDay: string;
  /** A bot routine's check before a run: the longest time without a run in seconds, or '' for no check. */
  runCheck: string};
const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const STEPS = [5, 10, 15, 30, 60, 120, 240];
const KIND_LABELS: Record<ScheduleKind, string> = {once: 'Once', interval: 'Repeats at an interval', daily: 'Every day',
  days: 'On chosen days', weekly: 'Every week', monthly: 'Every month'};
// The host refuses a longer name; the field stops at the same length.
export const NAME_LIMIT = 60;

export function browserZone() {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'; } catch (_) { return 'UTC'; }
}
/** The time zones the browser knows, with the current one and UTC; the server checks the choice again. */
function zones(current: string) {
  let names: string[] = [];
  try { names = (Intl as unknown as {supportedValuesOf?: (key: string) => string[]}).supportedValuesOf?.('timeZone') || []; }
  catch (_) { names = []; }
  return Array.from(new Set([current, 'UTC', ...names])).sort();
}
// "2026-10-20T09:00" in the routine's zone, for a datetime-local field.
function localInput(value: string | undefined | null, zone: string) {
  if (!value) return '';
  try {
    const parts = Object.fromEntries(new Intl.DateTimeFormat('en-CA', {timeZone: zone, year: 'numeric', month: '2-digit',
      day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'}).formatToParts(new Date(value))
      .map(part => [part.type, part.value]));
    return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`;
  } catch (_) { return value.slice(0, 16); }
}
/** An empty form in a zone; adapters fill what their routine holds. */
export function blankForm(zone: string, change: Partial<RoutineForm> = {}): RoutineForm {
  return {prompt: '', name: '', kind: 'days', at: '', count: '1', unit: 60, days: [0, 1, 2, 3, 4], start: '09:00',
    window: false, end: '17:00', step: '60', until: '', zone, monthDay: '1', runCheck: '', ...change};
}
/** A bot routine as the form shows it. */
export function botForm(item: Routine): RoutineForm {
  const zone = item.calendar?.timezone || item.timezone || browserZone();
  const every = item.every_seconds || 0;
  const unit: Unit = every && every % 86400 === 0 ? 86400 : every && every % 3600 === 0 ? 3600 : 60;
  const calendar = item.calendar;
  const minutes = (value: string) => Number(value.slice(0, 2)) * 60 + Number(value.slice(3, 5));
  const window = !!calendar && minutes(calendar.end_local) - minutes(calendar.start_local) >= every / 60;
  return blankForm(zone, {prompt: item.prompt, name: item.name || '', kind: calendar ? 'days' : every ? 'interval' : 'once',
    at: localInput(item.due, zone), count: every ? String(every / unit) : '1', unit, days: calendar?.weekdays || [0, 1, 2, 3, 4],
    start: calendar?.start_local || '09:00', window, end: calendar?.end_local || '17:00',
    step: window && every ? String(every / 60) : '60', until: localInput(item.until, zone),
    runCheck: item.check ? String(item.check.max_seconds) : ''});
}
/** The bot host's schedule spec of a form. */
export function routineSpec(form: RoutineForm): RoutineSpec {
  // The name always travels, so an empty field removes it.
  const spec: RoutineSpec = {prompt: form.prompt, name: form.name.trim()};
  if (form.kind === 'once') spec.due = form.at + ':00';
  else if (form.kind === 'interval') {
    spec.every = Number(form.count) * form.unit;
    if (form.at) spec.due = form.at + ':00';
  } else {
    spec.calendar = {weekdays: [...form.days].sort(), start_local: form.start,
      end_local: form.window ? form.end : form.start, timezone: form.zone};
    if (form.window) spec.every = Number(form.step) * 60;
  }
  if (form.kind !== 'once' && form.until) spec.until = form.until + ':00';
  // The check always travels too, so "No check" removes it. A one-time run has none.
  spec.check = form.kind === 'once' ? null : checkSpec(form.runCheck);
  return spec;
}
const nextRun = (routine: Routine, zone: string) => {
  try {
    return new Date(routine.due).toLocaleString([], {weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric',
      minute: '2-digit', timeZone: zone}) + ` (${zone})`;
  } catch (_) { return routine.due; }
};

/** What the backend says of a form before Save: a summary, or a refusal with the field it names. */
export type EditorCheck = {summary: ReactNode} | {refused: string; field: string | null};
/** What the backend says at Save. A conflict carries the current settings; `adopt` makes them the base of the next Save. */
export type EditorAnswer = {saved: true} | {conflict: {form: RoutineForm; adopt: () => void}}
  | {refused: string; field?: string | null} | {problem: string};

export type RoutineEditorProps = {
  /** The form's accessible name. */
  title: string;
  initial: RoutineForm;
  /** The kinds this backend accepts, in order. */
  kinds: ScheduleKind[];
  /** Bot schedules only: a time window, an end date, and an optional first run of an interval. */
  window?: boolean; until?: boolean; firstRun?: boolean;
  /** Bot routines only: the check before a run. */
  runCheck?: boolean;
  nameRequired?: boolean; nameLimit?: number; promptLimit?: number;
  /** The text under a name that another routine has; empty when no other routine has it. */
  duplicate?: (name: string) => string;
  /** The backend's check before Save; without it, Save checks. */
  check?: (form: RoutineForm) => Promise<EditorCheck>;
  /** A note under the schedule for the current form, such as the shorter-month rule. */
  hint?: (form: RoutineForm) => ReactNode;
  /** Fixed text under the form. */
  footnote?: ReactNode;
  submitLabel?: string;
  submit: (form: RoutineForm) => Promise<EditorAnswer>;
  close: (saved: boolean) => void;
  /** Which control takes focus first; a new `focusKey` moves focus there again. */
  focus?: 'name' | 'save'; focusKey?: number;
};

/** The shared routine editor: name, task, schedule, time zone, the backend's answer, and Save. */
export function RoutineEditor({title, initial, kinds, window: hasWindow = false, until: hasUntil = false, firstRun = false, runCheck = false,
    nameRequired = false, nameLimit = NAME_LIMIT, promptLimit, duplicate, check, hint, footnote, submitLabel = 'Save', submit,
    close, focus = 'name', focusKey}: RoutineEditorProps) {
  const id = useId();
  const [form, setForm] = useState<RoutineForm>(() => kinds.includes(initial.kind) ? initial : {...initial, kind: kinds[0]});
  const [shown, setShown] = useState<{summary?: ReactNode; refused?: string; field?: string | null; checking: boolean}>({checking: Boolean(check)});
  const [saving, setSaving] = useState(false), [problem, setProblem] = useState('');
  const [conflict, setConflict] = useState<{form: RoutineForm; adopt: () => void} | null>(null);
  const serial = useRef(0), locked = useRef(false), formRef = useRef<HTMLFormElement>(null);
  const key = JSON.stringify(form);
  useEffect(() => {
    if (!check) return;
    const mine = ++serial.current;
    setShown(value => ({...value, checking: true}));
    const timer = window.setTimeout(() => {
      check(form).then(result => {
        if (mine !== serial.current) return;
        setShown('summary' in result ? {summary: result.summary, checking: false}
          : {refused: result.refused || 'Check the routine settings.', field: result.field ?? null, checking: false});
      }, () => { if (mine === serial.current) setShown({refused: 'The next run could not be checked. Try again.', field: null, checking: false}); });
    }, 350);
    return () => window.clearTimeout(timer);
  }, [key]);
  useEffect(() => {
    const target = focus === 'save' ? formRef.current?.querySelector<HTMLElement>('button[type="submit"]')
      : formRef.current?.querySelector<HTMLElement>('input[name="name"]');
    target?.scrollIntoView({block: 'nearest'}); target?.focus();
  }, [focus, focusKey]);
  const set = (change: Partial<RoutineForm>) => {
    setForm(value => {
      const next = {...value, ...change};
      // One day a week is one radio; keep the first chosen day.
      if (change.kind === 'weekly') next.days = [value.days[0] ?? 0];
      return next;
    });
    setProblem('');
    if (!check) setShown({checking: false});
  };
  const visibleFields = ['name', 'prompt', 'timezone',
    ...(form.kind === 'once' ? ['due'] : []),
    ...(form.kind === 'interval' ? ['every', ...(firstRun ? ['due'] : [])] : []),
    ...(form.kind === 'days' || form.kind === 'weekly' ? ['calendar'] : []),
    ...(form.kind === 'days' ? ['every'] : []),
    ...(hasUntil && form.kind !== 'once' ? ['until'] : []), ...(runCheck && form.kind !== 'once' ? ['check'] : [])];
  const error = (field: string) => !shown.checking && shown.field === field && shown.refused
    ? <p className="field-error" id={`${id}-${field}-error`} role="alert">{shown.refused}</p> : null;
  const invalid = (field: string) => ({'aria-invalid': !shown.checking && shown.field === field,
    'aria-describedby': !shown.checking && shown.field === field ? `${id}-${field}-error` : undefined});
  const submitForm = async () => {
    if (locked.current || conflict) return;
    locked.current = true; setSaving(true); setProblem('');
    try {
      const result = await submit(form);
      if ('saved' in result) { close(true); return; }
      if ('conflict' in result) setConflict(result.conflict);
      else if ('refused' in result) setShown({refused: result.refused, field: result.field ?? null, checking: false});
      else setProblem(result.problem);
    } catch { setProblem('The routine was not saved. Refresh before trying again.'); }
    finally { locked.current = false; setSaving(false); }
  };
  const reload = () => { if (!conflict) return; conflict.adopt(); setForm(conflict.form); setConflict(null); };
  const general = !shown.checking && shown.refused && !visibleFields.includes(shown.field || '');
  const sameName = form.name.trim() && duplicate ? duplicate(form.name.trim()) : '';
  const oneDay = form.kind === 'weekly';
  return <form ref={formRef} className="routine-edit routine-form" aria-label={title}
    onSubmit={event => { event.preventDefault(); void submitForm(); }}
    onKeyDown={event => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        if (!saving) close(false);
      }
    }}>
    <label htmlFor={`${id}-name`}>Name{!nameRequired && <> <span className="muted">(optional)</span></>}</label>
    <input id={`${id}-name`} name="name" type="text" value={form.name} maxLength={nameLimit} required={nameRequired} autoComplete="off"
      placeholder="For example, Morning inbox summary" onChange={event => set({name: event.target.value})}
      {...invalid('name')}/>
    {error('name')}
    {sameName && <p className="muted small routine-name-duplicate">{sameName}</p>}
    <label htmlFor={`${id}-prompt`}>Task</label>
    <textarea id={`${id}-prompt`} name="prompt" value={form.prompt} rows={4} required maxLength={promptLimit}
      onChange={event => set({prompt: event.target.value})} {...invalid('prompt')}/>
    {error('prompt')}
    <label htmlFor={`${id}-kind`}>Runs</label>
    <select id={`${id}-kind`} name="kind" value={form.kind} onChange={event => set({kind: event.target.value as ScheduleKind})}>
      {kinds.map(kind => <option key={kind} value={kind}>{KIND_LABELS[kind]}</option>)}
    </select>
    {form.kind === 'once' && <>
      <label htmlFor={`${id}-at`}>Date and time</label>
      <input id={`${id}-at`} name="at" type="datetime-local" value={form.at} required onChange={event => set({at: event.target.value})} {...invalid('due')}/>
      {error('due')}
    </>}
    {form.kind === 'interval' && <>
      <fieldset className="routine-edit-row"><legend>Every</legend>
        <input aria-label="Interval" name="count" type="number" min={1} step={1} value={form.count} required
          onChange={event => set({count: event.target.value})} {...invalid('every')}/>
        <select aria-label="Interval unit" value={form.unit} onChange={event => set({unit: Number(event.target.value) as Unit})}>
          <option value={60}>minutes</option><option value={3600}>hours</option><option value={86400}>days</option>
        </select>
      </fieldset>
      {error('every')}
      {firstRun && <>
        <label htmlFor={`${id}-start`}>First run <span className="muted">(optional; one interval from now if empty)</span></label>
        <input id={`${id}-start`} type="datetime-local" value={form.at} onChange={event => set({at: event.target.value})} {...invalid('due')}/>
        {error('due')}
      </>}
    </>}
    {(form.kind === 'days' || oneDay) && <fieldset className="routine-edit-days" {...invalid('calendar')}><legend>{oneDay ? 'Day' : 'Days'}</legend>
      {DAYS.map((name, day) => <label key={name}><input type={oneDay ? 'radio' : 'checkbox'} name="days" checked={form.days.includes(day)}
        onChange={event => set({days: oneDay ? [day] : event.target.checked ? [...form.days, day] : form.days.filter(value => value !== day)})}/> {name}</label>)}
    </fieldset>}
    {form.kind === 'monthly' && <>
      <label htmlFor={`${id}-month-day`}>Day of the month</label>
      <input id={`${id}-month-day`} name="month_day" type="number" min={1} max={31} step={1} value={form.monthDay} required
        onChange={event => set({monthDay: event.target.value})}/>
    </>}
    {['daily', 'days', 'weekly', 'monthly'].includes(form.kind) && <>
      <label htmlFor={`${id}-time`}>{form.kind === 'days' && form.window ? 'From' : 'At'}</label>
      <input id={`${id}-time`} name="time" type="time" value={form.start} required onChange={event => set({start: event.target.value})}/>
    </>}
    {form.kind === 'days' && hasWindow && <>
      <label className="routine-edit-check"><input type="checkbox" checked={form.window}
        onChange={event => set({window: event.target.checked})}/> Repeat during a time window</label>
      {form.window && <fieldset className="routine-edit-row"><legend>Until, and how often</legend>
        <input aria-label="Window end" type="time" value={form.end} required onChange={event => set({end: event.target.value})}/>
        <select aria-label="Window interval" value={form.step} onChange={event => set({step: event.target.value})} {...invalid('every')}>
          {STEPS.map(minutes => <option key={minutes} value={minutes}>every {minutes < 60 ? `${minutes} min` : `${minutes / 60} h`}</option>)}
        </select>
      </fieldset>}
    </>}
    {(form.kind === 'days' || oneDay) && <>{error('calendar')}{form.kind === 'days' && error('every')}</>}
    {hasUntil && form.kind !== 'once' && <>
      <label htmlFor={`${id}-until`}>Ends <span className="muted">(optional)</span></label>
      <input id={`${id}-until`} type="datetime-local" value={form.until} onChange={event => set({until: event.target.value})} {...invalid('until')}/>
      {error('until')}
    </>}
    <label htmlFor={`${id}-zone`}>Time zone</label>
    <select id={`${id}-zone`} name="time_zone" value={form.zone} onChange={event => set({zone: event.target.value})} {...invalid('timezone')}>
      {zones(form.zone).map(name => <option key={name} value={name}>{name}</option>)}
    </select>
    {error('timezone')}
    {runCheck && form.kind !== 'once' && <>
      <label htmlFor={`${id}-check`}>Run only when there is something new</label>
      <CheckSelect id={`${id}-check`} value={form.runCheck} change={value => set({runCheck: value})} {...invalid('check')}
        interval={form.kind === 'interval' ? Number(form.count) * form.unit
          : runInterval(form.window ? Number(form.step) * 60 : 86400, form.window ? null : form.days)}/>
      {error('check')}
      <p className="muted small routine-check-hint">The check uses no model. It looks only for a new message from you in this
        conversation, not for new mail, files or web pages.</p>
    </>}
    {hint?.(form)}
    {check ? <div className="routine-edit-summary" role="status" aria-live="polite">
      {shown.checking ? <p className="muted">Checking the schedule…</p>
        : shown.summary ? shown.summary
        : general ? <p className="field-error">{shown.refused}</p> : <p className="muted">Correct the field marked above.</p>}
    </div> : general && <p className="field-error" role="alert">{shown.refused}</p>}
    {footnote}
    {conflict && <div className="routine-edit-conflict" role="alert">
      <p>This routine changed since you opened it. Your changes were not saved.</p>
      <button type="button" className="secondary" onClick={reload}>Load the current settings</button>
    </div>}
    {problem && <p className="field-error" role="alert">{problem}</p>}
    <div className="routine-edit-actions">
      <button type="submit" disabled={saving || !!conflict || (check ? shown.checking || !shown.summary : false)}>{saving ? 'Saving…' : submitLabel}</button>
      <button type="button" className="secondary" disabled={saving} onClick={() => close(false)}>Cancel</button>
    </div>
  </form>;
}

/** A bot routine's editor: the host previews each change and computes the next run. */
export function RoutineEditForm({item, describe, preview, save, close, others = []}: {item: Routine; describe: (routine: Routine) => string;
    preview: RoutinePreview; save: RoutineSave; close: (saved: boolean) => void; others?: string[]}) {
  const revision = useRef(item.revision ?? 0);
  return <RoutineEditor title={`Edit routine: ${item.name || describe(item)}`} initial={botForm(item)} kinds={['once', 'interval', 'days']}
    window until firstRun runCheck close={close}
    // A name need not be unique; the form only says when another routine of this bot has it.
    duplicate={name => others.some(other => other.trim().toLocaleLowerCase() === name.toLocaleLowerCase())
      ? 'Another routine of this agent has this name.' : ''}
    check={async form => {
      const result = await preview(routineSpec(form), form.zone);
      return result.routine ? {summary: <>{result.routine.name && <p className="routine-edit-name">{result.routine.name}</p>}
        <p><strong>{describe(result.routine)}</strong></p><p>Next run: {nextRun(result.routine, form.zone)}</p></>}
        : {refused: result.refused || 'Check the routine settings.', field: result.field ?? null};
    }}
    footnote={<p className="muted small">Changes apply from the next run. A run that already started keeps its earlier task.
      {item.paused ? ' It stays paused until you resume it.' : ''}{item.room ? ` Answers still post to ${item.room.name}.` : ''}</p>}
    submit={async form => {
      const result = await save(revision.current, routineSpec(form), form.zone);
      if (result.saved) return {saved: true};
      if (result.conflict && result.routine) {
        const current = result.routine;
        return {conflict: {form: botForm(current), adopt: () => { revision.current = current.revision ?? 0; }}};
      }
      if (result.refused) return {refused: result.refused, field: result.field ?? null};
      return {problem: 'The routine was not saved. Try again.'};
    }}/>;
}
