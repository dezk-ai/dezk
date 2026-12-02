/* Owner request 2026-10-23: a command that changed something the member cannot
 * see in the chat, such as /remember, also leaves a row in the conversation where it was typed.
 * The row exists only in this browser tab. It is not a message: the model never reads it, the
 * server never stores it, and a reload removes it. The composer's role=status line is still
 * what a screen reader hears. */
import {useMemo, useSyncExternalStore} from 'react';

export type LocalNoticeAction = {label: string; run: () => Promise<unknown>};
export type LocalNotice = {
  id: string;
  conversation: string;
  /** The newest turn when the command ran; the row shows after it. Null: before every turn. */
  after: string | null;
  /** Milliseconds since the epoch, so the ADR 0178 timeline shows the row only from then on. */
  at: number;
  tone: 'success';
  title: string;
  /** The member's own text, shown quoted on one line. */
  quote?: string;
  action?: LocalNoticeAction;
};

const EMPTY: LocalNotice[] = [];
let notices: LocalNotice[] = EMPTY;
const listeners = new Set<() => void>();
const changed = () => listeners.forEach(listener => listener());

export function addLocalNotice(notice: Omit<LocalNotice, 'id' | 'at'>) {
  notices = [...notices, {...notice, id: crypto.randomUUID(), at: Date.now()}];
  changed();
}

/** Sign-out removes every row, as it removes the turns. */
export function clearLocalNotices() {
  if (notices === EMPTY) return;
  notices = EMPTY;
  changed();
}

export function useLocalNotices(conversation: string): LocalNotice[] {
  const all = useSyncExternalStore(listener => { listeners.add(listener); return () => { listeners.delete(listener); }; },
    () => notices, () => notices);
  return useMemo(() => all.filter(notice => notice.conversation === conversation), [all, conversation]);
}
