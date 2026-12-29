/* ADR 0243 section 5: the host notes that the agents read before each reply,
 * through /chat/api/note_{read,append,save}. /remember adds one dated line
 * without a model turn, and /memory opens this view to read and edit them.
 * Both work whether the computer is on or off. Notes stay untrusted text. */
import {useEffect, useId, useRef, useState} from 'react';
import {authorizeChatToken, getSharedChatToken, rejectSharedChatToken} from './chat-token';
import {clientVersion, pageCsrf} from './client';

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

/* `profile` is the user profile, which every agent reads with the notes. */
export type NotesScope = 'bot' | 'shared' | 'profile';
type Note = {scope: NotesScope; exists: boolean; version: string; text: string; size: number; limit: number};
export type NotesFailure = 'refused' | 'busy' | 'filter' | 'unreachable' | 'unconfirmed';

export const NOTES_LIMIT = 16 * 1024;
const MESSAGES: Record<Exclude<NotesFailure, 'refused'>, string> = {
  busy: 'Notes are busy with another change. Try again in a moment.',
  filter: 'Your session or a security filter refused the request. Reload the page and try again.',
  unreachable: 'Notes could not be loaded right now. Try again.',
  unconfirmed: 'The change was not confirmed. Type /memory to check the notes before you try again.',
};
const FULL: Record<NotesScope, string> = {
  bot: "This agent's notes are full. Type /memory to tidy them, then try again.",
  shared: 'The shared notes are full. Type /memory to tidy them, then try again.',
  profile: 'The profile is too long. Make it shorter, then try again.',
};
/* The part that agents read before each reply, in characters. */
export const NOTES_BUDGET: Record<NotesScope, number> = {bot: 2200, shared: 2200, profile: 1400};
const CHANGED = 'The notes changed after you opened them. Refresh, then edit them again.';

export class NotesError extends Error {
  constructor(message: string, readonly reason: NotesFailure, readonly code = '') {super(message);}
}
/* The console line names the route, the failure class, and the error code. Never the note text. */
function failed(route: string, reason: NotesFailure, status: number, code = '', message = MESSAGES[reason as keyof typeof MESSAGES]) {
  console.warn(`[workspace-notes] ${route} failed: ${reason}, HTTP ${status || 'none'}${code ? `, error ${code}` : ''}`);
  return new NotesError(message, reason, code);
}

async function chatToken(force: boolean): Promise<string> {
  const existing = getSharedChatToken();
  if (!force && existing) return existing;
  const result = await authorizeChatToken(pageCsrf());
  return result.csrf;
}

async function call<T>(action: 'note_read' | 'note_append' | 'note_save', body: unknown, scope: NotesScope = 'bot', retried = false): Promise<T> {
  const write = action !== 'note_read';
  let csrf: string;
  try {csrf = await chatToken(retried);} catch {throw failed(action, 'filter', 0, 'authorize');}
  let response: Response;
  try {
    response = await fetch('/chat/api/' + action, {method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf, 'X-Client-Version': clientVersion},
      body: JSON.stringify(body)});
  } catch {
    throw failed(action, write ? 'unconfirmed' : 'unreachable', 0);
  }
  // The edge answers 403 before any effect; one retry takes a fresh chat token.
  if (response.status === 403 && !retried) {
    rejectSharedChatToken(csrf);
    return call<T>(action, body, scope, true);
  }
  if (response.status === 401 || response.redirected) {
    throw failed(action, 'filter', response.status || 401, 'signed-out',
      'Your sign-in has ended. Reload this page and sign in again.');
  }
  const json = (response.headers.get('Content-Type') || '').includes('application/json');
  const value = json ? await response.json().catch(() => null) : null;
  if (response.ok && value !== null) return value as T;
  const code = value && typeof value.error === 'string' ? value.error.slice(0, 32) : '';
  if (response.status === 422 && code) {
    throw failed(action, 'refused', 422, code, code === 'invalid-note' && typeof value.message === 'string' ? value.message
      : code === 'too-large' ? FULL[scope] : code === 'changed' ? CHANGED : 'The notes could not be saved. Check the text.');
  }
  if (response.status === 403) throw failed(action, 'filter', 403);
  if (response.status === 429) throw failed(action, 'busy', 429);
  throw failed(action, write ? 'unconfirmed' : 'unreachable', response.status);
}

const target = (scope: NotesScope, bot: string) => ({scope, bot: scope === 'bot' ? bot : ''});
export function readNote(scope: NotesScope, bot: string) {
  return call<Note>('note_read', target(scope, bot), scope);
}
/** The member's own day, so the dated line has the date that the member sees. */
export function localDay(now = new Date()) {
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}
/** /remember: one dated line at the end of the host note. */
export async function appendNote(scope: Exclude<NotesScope, 'profile'>, bot: string, text: string) {
  const result = await call<{scope: NotesScope; version: string; size: number; limit: number}>('note_append',
    {...target(scope, bot), text, date: localDay()}, scope);
  notesCacheGen++;
  notesCache.delete(noteKey(scope, bot));
  return result;
}
export async function saveNote(scope: NotesScope, bot: string, text: string, version: string) {
  const result = await call<{scope: NotesScope; version: string; size: number; limit: number}>('note_save',
    {...target(scope, bot), text, version}, scope);
  notesCacheGen++;
  notesCache.delete(noteKey(scope, bot));
  return result;
}

const size = (bytes: number) => bytes < 1024 ? `${bytes} B` : `${Math.round(bytes / 102.4) / 10} KiB`;
const bytes = (text: string) => new TextEncoder().encode(text).length;

/** /memory: the notes of this agent, shared notes, and profile, to read and edit. */
export function NotesView({bot}: {bot: string}) {
  const [scope, setScope] = useState<NotesScope>(bot ? 'bot' : 'shared');
  const [note, setNote] = useState<Note | null>(null);
  const [draft, setDraft] = useState('');
  const draftRef = useRef(draft);
  draftRef.current = draft;
  const [busy, setBusy] = useState('');
  const [message, setMessage] = useState<{text: string; error: boolean} | null>(null);
  const epoch = useRef(0);
  const heading = useId(), field = useId(), hint = useId();

  async function refresh(which = scope, force = false) {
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
    try {
      const read = await readNote(which, bot);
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
      const edited = cached !== undefined && !force && draftRef.current !== cached.text;
      if (!edited) {
        setNote(read);
        setDraft(read.text);
        draftRef.current = read.text;
      } else if (read.version !== cached.version) {
        setMessage({text: 'This note changed elsewhere while you were editing.', error: false});
      }
    } catch (error) {
      if (mine !== epoch.current) return;
      setMessage({text: error instanceof NotesError ? error.message : MESSAGES.unreachable, error: true});
    }
  }
  useEffect(() => {setMessage(null); void refresh(scope);}, [scope, bot]);

  async function run(key: string, action: () => Promise<string>) {
    if (busy) return;
    setBusy(key); setMessage(null);
    try {setMessage({text: await action(), error: false});}
    catch (error) {setMessage({text: error instanceof NotesError ? error.message : MESSAGES.unconfirmed, error: true});}
    finally {setBusy('');}
  }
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
      ? 'This agent reads these notes before each reply. Do not keep passwords or keys here.'
      : scope === 'profile'
      ? 'Your name, role, time zone, and preferences. Every agent reads it before each reply.'
      : 'Every agent reads these notes before each reply. Do not keep passwords or keys here.'}</p>
    {!note ? <p className="muted small">Loading…</p>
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
