/* ADR 0202 amendment of 2026-10-21: the open conversation's title and its Rename control.
 *
 * The title is the member's own choice, or the first message when there is none.
 * The chat controller owns the open conversation and the chat edge call; this
 * module keeps what the header shows and checks the limits before a call, so a
 * refusal is a plain message. The chat edge and the content service check the
 * same limits and the owner again; this check is an application guard only. */
import {useLayoutEffect, useRef, useState, useSyncExternalStore, type FormEvent, type KeyboardEvent} from 'react';

export const TITLE_LIMIT = 120;
// Control, format, surrogate, private-use, unassigned, and line or paragraph separators.
const UNPRINTABLE = /[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}]/u;

/** The trimmed title to send, or the plain reason it cannot be sent. An empty title restores the default. */
export function checkTitle(value: string): {title: string} | {problem: string} {
  const title = value.trim();
  if ([...title].length > TITLE_LIMIT) return {problem: `A title can have at most ${TITLE_LIMIT} characters.`};
  if (UNPRINTABLE.test(title)) return {problem: 'A title can have only printable text on one line.'};
  return {title};
}

/** `title` is null until the server's list names the open conversation. */
export type TitleState = {conversation: string | null; title: string | null; renamed: boolean};
let state: TitleState = {conversation: null, title: null, renamed: false};
const listeners = new Set<() => void>();
let renamer: ((title: string) => Promise<TitleState>) | null = null;

export function setConversationTitle(next: TitleState) {
  if (next.conversation === state.conversation && next.title === state.title && next.renamed === state.renamed) return;
  state = next;
  for (const listener of [...listeners]) listener();
}

export function useConversationTitle() {
  return useSyncExternalStore(listener => { listeners.add(listener); return () => { listeners.delete(listener); }; }, () => state);
}

/** The chat controller registers the function that calls the chat edge's `rename` action. */
export function setRenamer(next: ((title: string) => Promise<TitleState>) | null) { renamer = next; }

/** The one rename path: the header control and `/rename` both call it. */
export async function renameConversation(value: string): Promise<TitleState> {
  const checked = checkTitle(value);
  if ('problem' in checked) throw new TitleRefused(checked.problem);
  if (!renamer || !state.conversation) throw new TitleRefused('Open a conversation first.');
  return renamer(checked.title);
}

/** A rename that did not happen, with a plain reason. */
export class TitleRefused extends Error {}

export function ConversationTitle() {
  const current = useConversationTitle();
  const [editing, setEditing] = useState(false), [value, setValue] = useState(''), [problem, setProblem] = useState('');
  const [busy, setBusy] = useState(false), [said, setSaid] = useState('');
  const field = useRef<HTMLInputElement>(null), control = useRef<HTMLButtonElement>(null);
  const focusAfterCommit = useRef(false);
  useLayoutEffect(() => {
    if (!focusAfterCommit.current) return;
    const target = editing ? field.current : control.current;
    if (!target) return;
    focusAfterCommit.current = false;
    target.focus();
    if (editing) field.current?.select();
  }, [editing]);
  if (!current.conversation || current.title === null) return null;
  const shown = current.title || 'New conversation';
  const open = () => {
    focusAfterCommit.current = true;
    setValue(current.renamed ? current.title || '' : ''); setProblem(''); setSaid(''); setEditing(true);
  };
  const close = (message = '') => {
    focusAfterCommit.current = true;
    setEditing(false); setProblem(''); setSaid(message);
  };
  async function save(event?: FormEvent) {
    event?.preventDefault();
    if (busy) return;
    setBusy(true); setProblem('');
    try {
      const result = await renameConversation(value);
      close(result.renamed ? `Conversation renamed to ${result.title}.` : 'The conversation title is its first message again.');
    } catch (error) {
      setProblem(error instanceof TitleRefused ? error.message : 'The title could not be saved. Try again in a moment.');
      field.current?.focus();
    } finally { setBusy(false); }
  }
  const keys = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(); }
  };
  return <span className="chat-conversation-title" id="chat-conversation-title">
    <span className="crumb-sep" aria-hidden="true">›</span>
    {editing
      ? <form className="chat-rename-form" onSubmit={save} aria-label="Rename conversation">
          <label className="visually-hidden" htmlFor="chat-rename-input">Conversation title</label>
          <input id="chat-rename-input" ref={field} value={value} disabled={busy} autoComplete="off" enterKeyHint="done"
            placeholder={current.renamed ? '' : current.title || 'Title'} aria-invalid={!!problem}
            aria-describedby={'chat-rename-hint' + (problem ? ' chat-rename-problem' : '')}
            onChange={event => { setProblem(''); setValue(event.target.value); }} onKeyDown={keys}/>
          <button type="submit" className="secondary" disabled={busy}>Save</button>
          <button type="button" className="secondary" disabled={busy} onClick={() => close()}>Cancel</button>
          <span id="chat-rename-hint" className="visually-hidden">Up to {TITLE_LIMIT} characters. Leave it empty to use the first message as the title. Enter saves and Escape cancels.</span>
          {problem && <span id="chat-rename-problem" className="chat-rename-problem" role="alert">{problem}</span>}
        </form>
      : <>
          {/* The owner (2026-11-02): the header does not repeat the first question; it shows a title the member chose. */}
          {current.renamed && <span className="chat-conversation-name" title={shown}>{shown}</span>}
          <button type="button" ref={control} className="chat-rename" aria-label="Rename conversation" title="Rename conversation" onClick={open}>
            <svg width="14" height="14" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false"><path d="M14.5 3.5a1.8 1.8 0 0 1 2.5 2.5L7 16l-3.5 1 1-3.5 10-10z"/></svg></button>
        </>}
    <span className="visually-hidden" role="status">{said}</span>
  </span>;
}
