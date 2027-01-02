// The owner (2026-10-23): one Routines UI for bot routines (ADR 0042) and for the routines of the assistants
// (ADR 0155). Each backend keeps its own rules; an adapter maps it to the
// props here. This file holds the section, the compact list item, its actions, and the empty state. The
// shared editor is in routine-edit.tsx. Every text that comes from a routine is shown only as text.
import {useEffect, useRef, useState, type ReactNode} from 'react';
import {ConfirmButton} from './confirm';

/** A refusal whose message is plain text for the person, such as a server's error. Other failures use fixed text. */
export class RoutineFailure extends Error {}

const failure = (error: unknown, fallback: string) =>
  error instanceof RoutineFailure && error.message ? error.message : fallback;

/** Build the plain-text create prompt from a one-sentence routine request. */
export const routineCreatePrompt = (sentence: string) =>
  'Set up a routine: ' + sentence.trim().replace(/\s+/g, ' ');

const cleanRoutineText = (value: string) => value.replace(/[\u0000-\u001f\u007f]/g, ' ').replace(/\s+/g, ' ').trim();

/** Build an unsent chat draft asking the agent to edit a saved routine. */
export function routineEditDraft(label: string, when: string) {
  const cleanLabel = cleanRoutineText(label);
  const cleanWhen = cleanRoutineText(when);
  return cleanWhen ? `Edit the routine "${cleanLabel}" (${cleanWhen}): ` : `Edit the routine "${cleanLabel}": `;
}

/** Prepend an edit prompt while preserving any non-empty unsent composer draft. */
export function mergeEditDraft(current: string, prefix: string) {
  const kept = current.trim();
  if (!kept) return prefix;
  if (kept.startsWith(prefix.trimEnd())) return current;
  return `${prefix}\n${current}`;
}

/** The Routines heading, its add button, a short note, and the list or its empty state. */
export function RoutineSection({listId, add, note, quickAdd, status, empty, children}: {listId: string;
    add?: {id: string; label: string; title: string; disabled?: boolean; onClick: () => void}; note?: ReactNode;
    quickAdd?: {disabled?: boolean; placeholder?: string; submitLabel?: string; onSubmit: (sentence: string) => Promise<boolean> | boolean};
    status?: ReactNode; empty?: ReactNode; children?: ReactNode}) {
  const [quickText, setQuickText] = useState(''), [quickSending, setQuickSending] = useState(false), [quickError, setQuickError] = useState('');
  const quickLocked = useRef(false);
  const placeholder = quickAdd?.placeholder || 'Type what should happen and when';
  const submitLabel = quickAdd?.submitLabel || 'Ask agent';
  const submitQuick = async () => {
    if (!quickAdd || quickAdd.disabled || quickLocked.current) return;
    const sentence = quickText.trim();
    if (!sentence) return;
    quickLocked.current = true; setQuickSending(true); setQuickError('');
    try {
      const sent = await quickAdd.onSubmit(sentence);
      if (sent) { setQuickText(''); setQuickError(''); }
      else setQuickError('The agent cannot take a request right now. Your text was kept.');
    } catch (error) {
      setQuickError(failure(error, 'The agent cannot take a request right now. Your text was kept.'));
    } finally {
      quickLocked.current = false; setQuickSending(false);
    }
  };
  return <>
    <div className="section-row"><h3>Routines</h3>{add && <button id={add.id} type="button" className="icon"
      title={add.title} aria-label={add.label} disabled={add.disabled} onClick={add.onClick}>+</button>}</div>
    {note}
    {quickAdd && <form className="routine-quick-add" onSubmit={event => { event.preventDefault(); void submitQuick(); }}>
      <input type="text" className="routine-quick-input" aria-label={placeholder} placeholder={placeholder}
        value={quickText} disabled={Boolean(quickAdd.disabled) || quickSending}
        onChange={event => { setQuickText(event.target.value); if (quickError) setQuickError(''); }}/>
      <button type="submit" className="secondary routine-quick-submit"
        disabled={Boolean(quickAdd.disabled) || quickSending || !quickText.trim()}>{quickSending ? 'Sending…' : submitLabel}</button>
    </form>}
    {quickError && <p className="routine-error routine-quick-error" role="alert">{quickError}</p>}
    {status}
    <ul id={listId} className="routine-list">{empty ? <li className="chat-schedule muted routine-empty">{empty}</li> : children}</ul>
  </>;
}

/** The one muted line under the heading, with Learn more when there is more to read. */
export function RoutineNote({children, more}: {children: ReactNode; more?: {controls: string; open: () => void}}) {
  return <p className="muted small routine-note">{children}{more && <>{' '}
    <button type="button" className="assistant-learn-more" aria-controls={more.controls} onClick={more.open}>Learn more</button></>}</p>;
}

export type RoutineItemProps = {
  id: string;
  /** The routine's name, or the first sentence of its task. */
  label: string;
  prompt: string;
  /** The schedule in words, in the zone the person reads it in. */
  when: string;
  paused: boolean;
  /** The next and the last run, one line each. */
  lines?: ReactNode[];
  /** Notes under the lines: why it is paused or stopped. */
  notes?: ReactNode;
  /** More under the task when the person opens it, such as the continuation limits. */
  details?: ReactNode;
  /** A block under the notes, such as the room a routine posts to. */
  extra?: ReactNode;
  results?: () => void;
  run?: {start: () => Promise<unknown>; disabled?: boolean};
  /** Pause or resume; only a routine that can pause has it. */
  pause?: (paused: boolean) => Promise<unknown>;
  /** The editor, drawn under the item while `editing`. */
  edit?: {editing: boolean; open: () => void; editor: ReactNode};
  /** Opens a pre-filled, unsent chat prompt asking the agent to edit this routine. */
  askEdit?: () => void;
  remove: {run: () => Promise<unknown>; question: string};
  busy?: boolean;
};

/** One routine in a compact list: name, schedule, next and last run, paused state, and its actions. */
export function RoutineItem({id, label, prompt, when, paused, lines = [], notes, details, extra, results, run, pause, edit,
    askEdit, remove, busy = false}: RoutineItemProps) {
  const [working, setWorking] = useState<'' | 'pause' | 'run'>(''), [error, setError] = useState('');
  const locked = useRef(false), editButton = useRef<HTMLButtonElement>(null), wasEditing = useRef(false);
  // A closed editor gives focus back to its Edit button.
  useEffect(() => {
    if (wasEditing.current && !edit?.editing) window.setTimeout(() => editButton.current?.focus());
    wasEditing.current = Boolean(edit?.editing);
  }, [edit?.editing]);
  const act = async (kind: 'pause' | 'run', work: () => Promise<unknown>, fallback: string) => {
    if (locked.current) return;
    locked.current = true; setWorking(kind); setError('');
    try { await work(); } catch (problem) { setError(failure(problem, fallback)); }
    finally { locked.current = false; setWorking(''); }
  };
  const deleting = async () => {
    setError('');
    try { await remove.run(); }
    catch (problem) { setError(failure(problem, 'Deletion could not be confirmed. Refresh before trying again.')); throw problem; }
  };
  const idle = busy || working !== '';
  return <li className={'chat-schedule routine-item' + (paused ? ' paused' : '')} data-routine={id}>
    <details className="prompt" data-schedule={id}><summary>{label}</summary><p className="routine-instructions">{prompt}</p>{details}</details>
    <span className="muted routine-when">{paused ? 'Paused · ' : ''}{when}</span>
    {lines.filter(Boolean).map((line, index) => <span key={index} className="routine-line">{line}</span>)}
    {notes}
    {extra}
    {error && <p className="routine-error" role="alert">{error}</p>}
    <div className="routine-buttons">
      {results && <button type="button" className="quiet routine-results-trigger" disabled={busy}
        aria-label={`Results of routine: ${label}`} onClick={results}>Results</button>}
      {run && <button type="button" className="quiet routine-run" disabled={idle || run.disabled}
        aria-label={`Run routine now: ${label}`}
        onClick={() => void act('run', run.start, 'It was not started. Try again.')}>{working === 'run' ? 'Starting…' : 'Run now'}</button>}
      {pause && <button type="button" className="quiet routine-pause" disabled={idle}
        aria-label={`${paused ? 'Resume' : 'Pause'} routine: ${label}`}
        onClick={() => void act('pause', () => pause(!paused), paused ? 'It was not resumed. Refresh before trying again.'
          : 'It was not paused. Refresh before trying again.')}>
        {working === 'pause' ? (paused ? 'Resuming…' : 'Pausing…') : paused ? 'Resume' : 'Pause'}</button>}
      {edit && <button ref={editButton} type="button" className="quiet routine-edit-trigger" disabled={idle || edit.editing}
        aria-label={`Edit routine: ${label}`} aria-expanded={edit.editing} onClick={edit.open}>Edit</button>}
      {askEdit && <button type="button" className="quiet routine-ask-edit-trigger" disabled={idle}
        aria-label={`Ask agent to edit: ${label}`} onClick={askEdit}>Ask agent to edit</button>}
    </div>
    {edit?.editing && edit.editor}
    <ConfirmButton label={<span aria-hidden="true">×</span>} className="panel-remove-trigger routine-cancel-trigger routine-delete-trigger"
      ariaLabel={`Delete routine: ${label}`} title={`Delete routine: ${label}`} disabled={idle} danger wait
      groupLabel="Confirm routine deletion" question={remove.question} confirm="Delete routine" cancel="Keep routine"
      onConfirm={deleting}/>
  </li>;
}

/** The delete question: the label as text, and what deletion keeps. */
export const deleteQuestion = (label: string, keeps = '') => `Delete “${label}”? It will not run again.${keeps ? ' ' + keeps : ''}`;
