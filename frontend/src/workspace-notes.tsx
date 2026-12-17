/* ADR 0024 and ADR 0202 amendments of 2026-10-22: the workspace notes that the
 * bots read before each reply, through the Files edge notes routes. /remember
 * adds one dated line without a model turn, and /memory opens this view to read and edit them.
 * The page grants nothing: the edge and the guest check every call. The
 * notes stay untrusted workspace text, and every bot on the computer can read the shared notes.
 * The page never starts the computer by itself and never repeats a write automatically. Its status
 * reads and its Start computer control go through the one computer controller (computer-state.ts). */
import {useEffect, useId, useRef, useState} from 'react';
import {computerState, ComputerRequestError, filesToken, readComputer, requestComputer, START_WAIT_MS, startComputer, waitUntilAwake,
  type ComputerStatus} from './computer-state';

const MAX_NOTES_CACHE = 16;
const notesCache = new Map<string, Note>();
let notesCacheGen = 0;
let notesClearGen = 0;
const noteKey = (scope: NotesScope, bot: string) => `${scope}:${scope === 'bot' ? bot : ''}`;

function clearNotesCache() {
  notesCacheGen++;
  notesClearGen++;
  notesCache.clear();
}
if (typeof window !== 'undefined') {
  window.addEventListener('platform-signed-out', clearNotesCache);
  window.addEventListener('pagehide', clearNotesCache);
}

/* `profile` is the user profile, USER.md, which every bot reads with the notes. */
export type NotesScope = 'bot' | 'shared' | 'profile';
type Status = ComputerStatus;
type Note = {scope: NotesScope; exists: boolean; version: string; text: string; size: number; limit: number};
export type NotesFailure = 'off' | 'update' | 'refused' | 'busy' | 'filter' | 'unreachable' | 'unconfirmed';

export const NOTES_LIMIT = 16 * 1024;
export const NOTES_OFF = 'Your computer is off. Start it, then try again.';
const NOTES_UPDATE = 'Your computer cannot change notes from here yet. Ask your agent to remember it, or try again after your computer is updated.';
const MESSAGES: Record<Exclude<NotesFailure, 'refused'>, string> = {
  off: NOTES_OFF,
  update: NOTES_UPDATE,
  busy: 'Files is busy with another change. Try again in a moment.',
  filter: 'Your session or a security filter refused the request. Reload the page and try again.',
  unreachable: 'Files could not reach your computer. Try again.',
  unconfirmed: 'The change was not confirmed. Type /memory to check the notes before you try again.',
};
const FULL: Record<NotesScope, string> = {
  bot: "This agent's notes are full. Type /memory to tidy them, then try again.",
  shared: 'The shared notes are full. Type /memory to tidy them, then try again.',
  profile: 'The profile is too long. Make it shorter, then try again.',
};
/* The part that bots read before each reply, in characters (the guest tool's budgets). */
export const NOTES_BUDGET: Record<NotesScope, number> = {bot: 2200, shared: 2200, profile: 1400};
const CHANGED = 'The notes changed on your computer after you opened them. Refresh, then edit them again.';

export class NotesError extends Error {
  constructor(message: string, readonly reason: NotesFailure, readonly code = '') {super(message);}
}
/* The console line names the route, the failure class, and the edge's error code. Never the note text. */
function failed(route: string, reason: NotesFailure, status: number, code = '', message = MESSAGES[reason as keyof typeof MESSAGES]) {
  console.warn(`[workspace-notes] ${route} failed: ${reason}, HTTP ${status || 'none'}${code ? `, error ${code}` : ''}`);
  return new NotesError(message, reason, code);
}

async function call<T>(url: string, body: unknown, scope: NotesScope = 'bot', retried = false): Promise<T> {
  const route = url.split('/').slice(-2).join('/'), write = /\/notes\/(append|save)$/.test(url);
  let csrf: string;
  try {csrf = await filesToken(retried);} catch {throw failed(route, 'filter', 0, 'authorize');}
  let response: Response;
  try {
    response = await fetch(url, {method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf}, body: JSON.stringify(body)});
  } catch {
    throw failed(route, write ? 'unconfirmed' : 'unreachable', 0);
  }
  // The edge answers 403 before any effect; one retry takes a fresh Files token.
  if (response.status === 403 && !retried) return call<T>(url, body, scope, true);
  const json = (response.headers.get('Content-Type') || '').includes('application/json');
  const value = json ? await response.json().catch(() => null) : null;
  if (response.ok && value !== null) return value as T;
  const code = value && typeof value.error === 'string' ? value.error.slice(0, 32) : '';
  if (response.status === 422 && code) {
    throw failed(route, 'refused', 422, code, code === 'invalid-note' && typeof value.message === 'string' ? value.message
      : code === 'too-large' ? FULL[scope] : code === 'changed' ? CHANGED : 'The notes could not be saved. Check the text.');
  }
  throw await failure(route, response.status, write);
}
/* The failure class of a refused notes route, or of a status read or start of the computer
 * controller, by its HTTP status. */
async function failure(route: string, status: number, write = false) {
  if (status === 409) return failed(route, 'off', 409);
  if (status === 403) return failed(route, 'filter', 403);
  if (status === 429) return failed(route, 'busy', 429);
  if (status === 404 && route !== 'files/status') {
    // The edge answers 404 for every other failure, also when the computer's image has no
    // workspace-notes-v1. That check comes before any guest call.
    const computer = await readComputer();
    if (computer.state === 'awake' && computer.notes !== true) return failed(route, 'update', 404, 'no-notes-feature');
    if (computer.state === 'asleep') return failed(route, 'off', 404);
  }
  return failed(route, write ? 'unconfirmed' : 'unreachable', status);
}
/** The notes failure of a refused start of the computer controller, for the notes messages. */
export const notesStartFailure = (error: unknown) =>
  failure('files/start', error instanceof ComputerRequestError ? error.status : 0);
const target = (scope: NotesScope, bot: string) => ({scope, bot: scope === 'bot' ? bot : ''});
export function readNote(scope: NotesScope, bot: string) {
  return call<Note>('/workspace/notes/read', target(scope, bot), scope);
}
/** The member's own day, so the dated line has the date that the member sees. */
export function localDay(now = new Date()) {
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}
/** /remember: one dated line at the end of the note, under the guest tool's lock. */
export async function appendNote(scope: Exclude<NotesScope, 'profile'>, bot: string, text: string) {
  const result = await call<{scope: NotesScope; version: string; size: number; limit: number}>('/workspace/notes/append',
    {...target(scope, bot), text, date: localDay()}, scope);
  notesCacheGen++;
  notesCache.delete(noteKey(scope, bot));
  return result;
}
export async function saveNote(scope: NotesScope, bot: string, text: string, version: string) {
  const result = await call<{scope: NotesScope; version: string; size: number; limit: number}>('/workspace/notes/save',
    {...target(scope, bot), text, version}, scope);
  notesCacheGen++;
  notesCache.delete(noteKey(scope, bot));
  return result;
}

const size = (bytes: number) => bytes < 1024 ? `${bytes} B` : `${Math.round(bytes / 102.4) / 10} KiB`;
const bytes = (text: string) => new TextEncoder().encode(text).length;

/** /memory: the notes of this bot, or the shared notes, to read and edit. */
export function NotesView({bot}: {bot: string}) {
  const [scope, setScope] = useState<NotesScope>(bot ? 'bot' : 'shared');
  const [status, setStatus] = useState<Status | null>(null);
  const [note, setNote] = useState<Note | null>(null);
  const [draft, setDraft] = useState('');
  const draftRef = useRef(draft);
  draftRef.current = draft;
  const [busy, setBusy] = useState('');
  const [message, setMessage] = useState<{text: string; error: boolean} | null>(null);
  const [starting, setStarting] = useState(false);
  const epoch = useRef(0);
  const heading = useId(), field = useId(), hint = useId();

  async function refresh(which = scope, forceStatus = false) {
    const mine = ++epoch.current;
    const gen = notesCacheGen;
    const key = noteKey(which, bot);
    const cached = notesCache.get(key);
    if (cached) {
      notesCache.delete(key);
      notesCache.set(key, cached);
      setNote(cached);
      draftRef.current = cached.text;
      setDraft(cached.text);
    } else {
      setNote(null);
    }
    let statusResolved = false;
    try {
      const knownStatus = computerState().status;
      let value: Status;
      if (!forceStatus && knownStatus && knownStatus.state === 'awake' && knownStatus.notes) {
        value = knownStatus;
      } else {
        try {value = await requestComputer();}
        catch (error) {throw await failure('files/status', error instanceof ComputerRequestError ? error.status : 0);}
        if (mine !== epoch.current) return;
      }
      setStatus(value);
      if (value.state !== 'awake' || !value.notes) return;
      statusResolved = true;
      let read: Note;
      try {
        read = await readNote(which, bot);
      } catch (err) {
        if (mine !== epoch.current) return;
        if (!forceStatus && err instanceof NotesError && err.reason === 'off') {
          return refresh(which, true);
        }
        throw err;
      }
      if (mine !== epoch.current) return;
      if (gen === notesCacheGen) {
        if (notesCache.has(key)) notesCache.delete(key);
        notesCache.set(key, read);
        while (notesCache.size > MAX_NOTES_CACHE) {
          const oldest = notesCache.keys().next().value;
          if (oldest === undefined) break;
          notesCache.delete(oldest);
        }
      }
      const edited = cached !== undefined && !forceStatus && draftRef.current !== cached.text;
      if (!edited) {
        setNote(read);
        setDraft(read.text);
        draftRef.current = read.text;
      } else if (read.version !== cached.version) {
        setMessage({text: 'This note changed elsewhere while you were editing.', error: false});
      }
    } catch (error) {
      if (mine !== epoch.current) return;
      if (error instanceof NotesError && error.reason === 'off') setStatus({state: 'asleep'});
      else setMessage({text: error instanceof NotesError ? error.message : MESSAGES.unreachable, error: true});
    }
  }
  useEffect(() => {setMessage(null); void refresh(scope);}, [scope, bot]);
  // A start waits for the one status poll of the computer controller, not a poll of its own.
  useEffect(() => {
    if (!starting) return;
    const leave = new AbortController();
    void waitUntilAwake(START_WAIT_MS, leave.signal).then(awake => {
      if (leave.signal.aborted) return;
      setStarting(false);
      if (awake) void refresh(); else setMessage({text: 'Your computer did not start in time.', error: true});
    });
    return () => leave.abort();
  }, [starting]);

  async function run(key: string, action: () => Promise<string>) {
    if (busy) return;
    setBusy(key); setMessage(null);
    try {setMessage({text: await action(), error: false});}
    catch (error) {setMessage({text: error instanceof NotesError ? error.message : MESSAGES.unconfirmed, error: true});}
    finally {setBusy('');}
  }
  const start = () => run('start', async () => {
    const value = await startComputer().catch(async error => {throw await notesStartFailure(error);});
    if (value.state === 'awake') {await refresh(); return 'Your computer is on.';}
    setStarting(true);
    return 'Starting your computer…';
  });
  const save = () => run('save', async () => {
    if (!note) return '';
    if (bytes(draft) > NOTES_LIMIT) throw new NotesError('The notes can be at most 16 KiB. Make them shorter.', 'refused');
    ++epoch.current;
    const clearGen = notesClearGen;
    const saved = await saveNote(scope, bot, draft, note.version);
    const updated = {...note, exists: !!draft, version: saved.version, text: draft, size: saved.size};
    if (clearGen === notesClearGen) notesCache.set(noteKey(scope, bot), updated);
    setNote(updated);
    return draft ? 'Saved the notes.' : 'Cleared the notes.';
  });

  const where = scope === 'bot' ? `hermes/memories/bots/${bot}/MEMORY.md`
    : scope === 'profile' ? 'hermes/memories/USER.md' : 'hermes/memories/MEMORY.md';
  const changed = !!note && draft !== note.text;
  const used = bytes(draft);
  const characters = draft.replace(/\n+$/, '').length, budget = NOTES_BUDGET[scope];
  return <section className="workspace-notes" aria-labelledby={heading}>
    <div className="section-row">
      <h2 className="eyebrow" id={heading}>NOTES</h2>
      <div className="workspace-notes-scope" role="group" aria-label="Which notes">
        {bot && <button type="button" className="secondary small-button" aria-pressed={scope === 'bot'} disabled={!!busy}
          onClick={() => setScope('bot')}>This agent</button>}
        <button type="button" className="secondary small-button" aria-pressed={scope === 'shared'} disabled={!!busy}
          onClick={() => setScope('shared')}>Shared</button>
        <button type="button" className="secondary small-button" aria-pressed={scope === 'profile'} disabled={!!busy}
          onClick={() => setScope('profile')}>Profile</button>
      </div>
    </div>
    <p className="muted small">{scope === 'bot'
      ? 'This agent reads these notes before each reply. Other agents on your computer can still open the file.'
      : scope === 'profile'
      ? 'Your profile: your name, role, time zone, and how you like answers. Every agent on your computer reads it before each reply, and each one can change it.'
      : 'Every agent on your computer reads these notes before each reply, and each one can change them.'}
      {' '}Notes are text on your computer. They do not change your company's rules. Do not keep passwords or keys here.</p>
    <p className="muted small workspace-notes-path">On your computer: <code>/run/workspace/{where}</code></p>
    {!status ? <p className="muted small">Checking your computer…</p>
      : status.state === 'asleep' ? <div className="workspace-notes-off">
          <p className="muted small">{NOTES_OFF}</p>
          <button type="button" className="secondary" disabled={!!busy || starting} onClick={() => void start()}>
            {starting ? 'Starting…' : 'Start computer'}</button></div>
      : status.state !== 'awake' ? <div className="workspace-notes-off">
          <p className="muted small">The notes are not available right now.</p>
          <button type="button" className="secondary" disabled={!!busy} onClick={() => void refresh(scope, true)}>Refresh</button></div>
      : !status.notes ? <p className="muted small">{NOTES_UPDATE}</p>
      : !note ? <p className="muted small">Loading…</p>
      : <form className="workspace-notes-form" onSubmit={event => {event.preventDefault(); void save();}}>
          <label htmlFor={field}>{scope === 'bot' ? 'Notes of this agent' : scope === 'profile' ? 'Your profile' : 'Shared notes'}</label>
          <textarea id={field} value={draft} rows={14} spellCheck={false} aria-describedby={hint}
            placeholder={scope === 'profile' ? 'No profile yet. Ask an agent to remember your name, role, or time zone.'
              : 'No notes yet. Type /remember and a fact in the chat to add one.'}
            onChange={event => setDraft(event.target.value)}/>
          <p id={hint} className={'muted small num' + (used > NOTES_LIMIT ? ' error' : '')}>{size(used)} of 16 KiB.
            {' '}{characters > budget
              ? `Agents read the first ${budget.toLocaleString('en-US')} of ${characters.toLocaleString('en-US')} characters before each reply.`
              : `Agents read all of it before each reply (${characters.toLocaleString('en-US')} of ${budget.toLocaleString('en-US')} characters).`}
            {' '}Lines with only § separate entries.</p>
          <div className="workspace-notes-actions">
            <button type="submit" disabled={!!busy || !changed || used > NOTES_LIMIT}>{busy === 'save' ? 'Saving…' : 'Save'}</button>
            <button type="button" className="secondary" disabled={!!busy || !changed} onClick={() => setDraft(note.text)}>Undo changes</button>
            <button type="button" className="secondary" disabled={!!busy} onClick={() => void refresh(scope, true)}>Refresh</button>
          </div>
        </form>}
    {message?.text && <p className={'skill-note' + (message.error ? ' error' : '')} role={message.error ? 'alert' : 'status'}>{message.text}</p>}
  </section>;
}
