/* ADR 0202 amendment of 2026-10-21: the open conversation's title and its Rename control.
 *
 * The title is the member's own choice, or the first message when there is none.
 * The chat controller owns the open conversation and the chat edge call; this
 * module keeps what the header shows and checks the limits before a call, so a
 * refusal is a plain message. The chat edge and the content service check the
 * same limits and the owner again; this check is an application guard only. */
import {useSyncExternalStore} from 'react';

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
  if (!current.conversation || current.title === null || !current.renamed) return null;
  const shown = current.title || 'New conversation';
  return <span className="chat-conversation-title" id="chat-conversation-title">
    <span className="crumb-sep" aria-hidden="true">›</span>
    <span className="chat-conversation-name" title={shown}>{shown}</span>
  </span>;
}
