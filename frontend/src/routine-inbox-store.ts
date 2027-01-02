/* Member-scoped Routine Inbox store: groups scheduled routine runs per routine with
 * read/unread and archive state. Archiving hides a run from the inbox without deleting
 * conversation history or activity records.
 * Pure leaf module (imports only React, ./client, and ./page-reader) to keep zero circular imports.
 * Application guard only: opening a run still goes through the authorized chat edge. */
import {useSyncExternalStore} from 'react';
import {pageCsrf} from './client';
import {pageReader} from './page-reader';

export type RoutineInboxSection = 'inbox' | 'unread' | 'archived';

export type RoutineRunStatus =
  | 'completed'
  | 'running'
  | 'paused'
  | 'canceled'
  | 'failed'
  | 'nothing_to_report';

export type RoutineInboxRun = {
  message: string;
  conversation: string;
  cursor: number;
  outcome: string;
  silent: boolean;
  status: RoutineRunStatus;
  summary: string;
  started_at?: number | string | null;
  finished_at?: number | string | null;
  failure_code?: string;
  failure_message?: string;
  problem?: {count: number; categories: string[]; at: string};
};

export type RoutineInboxItem = {
  id: string;
  label: string;
  conversation: string;
  prompt: string;
  state: string;
  due: string;
  fired_count: number;
  fired_at: string | null;
  bot?: string;
  bot_name?: string;
  every_seconds?: number;
  timezone?: string;
  calendar?: {weekdays: number[]; start_local: string; end_local: string; timezone: string};
  paused?: string;
  stopped?: {reason: string; at: string};
  room?: {name: string; state: string};
  runs: RoutineInboxRun[];
};

export type RoutineRunState = {
  schedule_id: string;
  read: boolean;
  archived: boolean;
  read_at: string | null;
  archived_at: string | null;
};

export type RoutineInboxState = {
  status: 'idle' | 'loading' | 'ready' | 'failed';
  error: string;
  routines: RoutineInboxItem[];
  states: Record<string, RoutineRunState>;
};

const API = '/account/routine-inbox';
const EMPTY: RoutineInboxState = {
  status: 'idle',
  error: '',
  routines: [],
  states: {},
};

let state: RoutineInboxState = EMPTY;
let epoch = 0;
let inFlight: Promise<void> | null = null;
const listeners = new Set<() => void>();

function emit() {
  for (const listener of [...listeners]) listener();
}

function setState(patch: Partial<RoutineInboxState>) {
  state = {...state, ...patch};
  emit();
}

export function resetRoutineInbox() {
  epoch++;
  inFlight = null;
  state = EMPTY;
  emit();
}

if (typeof window !== 'undefined') {
  window.addEventListener('platform-signed-out', resetRoutineInbox);
  window.addEventListener('pagehide', resetRoutineInbox);
}

export function useRoutineInbox(): RoutineInboxState {
  return useSyncExternalStore(
    listener => {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    () => state,
  );
}

export const ROUTINE_INBOX_SECTIONS: readonly {id: RoutineInboxSection; label: string}[] = [
  {id: 'inbox', label: 'Inbox'},
  {id: 'unread', label: 'Unread'},
  {id: 'archived', label: 'Archived'},
];

export function routineInboxSectionOf(value: string | null | undefined): RoutineInboxSection {
  return ROUTINE_INBOX_SECTIONS.some(item => item.id === value) ? (value as RoutineInboxSection) : 'inbox';
}

export const isRunRead = (run: RoutineInboxRun, states: Record<string, RoutineRunState>) =>
  Boolean(states[run.message]?.read);

export const isRunArchived = (run: RoutineInboxRun, states: Record<string, RoutineRunState>) =>
  Boolean(states[run.message]?.archived);

export const isRunUnread = (run: RoutineInboxRun, states: Record<string, RoutineRunState>) =>
  !isRunRead(run, states) && !isRunArchived(run, states);

export const routineUnreadCount = (routine: RoutineInboxItem, states: Record<string, RoutineRunState>) =>
  routine.runs.filter(run => isRunUnread(run, states)).length;

export function routinePrimaryRun(
  routine: RoutineInboxItem,
  states: Record<string, RoutineRunState>,
  section: RoutineInboxSection,
): RoutineInboxRun | null {
  if (section === 'archived') {
    return routine.runs.find(run => isRunArchived(run, states)) ?? routine.runs[0] ?? null;
  }
  if (section === 'unread') {
    return routine.runs.find(run => isRunUnread(run, states)) ?? routine.runs[0] ?? null;
  }
  return routine.runs.find(run => !isRunArchived(run, states)) ?? routine.runs[0] ?? null;
}

export function filterRoutinesForSection(
  routines: RoutineInboxItem[],
  states: Record<string, RoutineRunState>,
  section: RoutineInboxSection,
  query: string,
): RoutineInboxItem[] {
  const normalized = query.trim().toLowerCase();
  return routines.filter(routine => {
    const hasActiveRun = routine.runs.some(run => !isRunArchived(run, states));
    const hasUnreadRun = routine.runs.some(run => isRunUnread(run, states));
    const hasArchivedRun = routine.runs.some(run => isRunArchived(run, states));
    if (section === 'inbox') {
      if (!hasActiveRun && !(routine.runs.length === 0 && routine.state === 'pending')) return false;
    } else if (section === 'unread') {
      if (!hasUnreadRun) return false;
    } else if (!hasArchivedRun) {
      return false;
    }
    if (!normalized) return true;
    return (
      routine.label.toLowerCase().includes(normalized)
      || (routine.bot_name || '').toLowerCase().includes(normalized)
      || routine.prompt.toLowerCase().includes(normalized)
      || routine.runs.some(run => run.summary.toLowerCase().includes(normalized))
    );
  });
}

export async function loadRoutineInbox(force = false): Promise<void> {
  if (!force && state.status === 'ready') return;
  if (inFlight) return inFlight;
  const mine = epoch;
  if (state.status !== 'ready') setState({status: 'loading', error: ''});
  const request = (async () => {
    try {
      const reader = pageReader();
      if (!reader) {
        if (mine === epoch) {
          setState({status: 'failed', error: 'Routine inbox is unavailable right now.'});
        }
        return;
      }
      const [inboxResult, stateResponse] = await Promise.all([
        reader('routine_inbox', {}) as Promise<{routines?: RoutineInboxItem[]}>,
        fetch(API, {credentials: 'same-origin', cache: 'no-store'}),
      ]);
      if (mine !== epoch) return;
      if (!stateResponse.ok || stateResponse.redirected) {
        setState({
          status: state.status === 'ready' ? 'ready' : 'failed',
          error: 'Routine inbox state could not be loaded.',
        });
        return;
      }
      const stateData = await stateResponse.json();
      if (mine !== epoch) return;
      const routines = Array.isArray(inboxResult?.routines) ? inboxResult.routines : [];
      const states = stateData?.states && typeof stateData.states === 'object' ? stateData.states : {};
      setState({status: 'ready', error: '', routines, states});
    } catch {
      if (mine === epoch) {
        setState({
          status: state.status === 'ready' ? 'ready' : 'failed',
          error: 'Routine inbox could not be loaded.',
        });
      }
    } finally {
      if (mine === epoch) inFlight = null;
    }
  })();
  inFlight = request;
  return request;
}

export async function updateRoutineRuns(
  action: 'mark_read' | 'mark_unread' | 'archive' | 'unarchive',
  entries: {schedule_id: string; message_id: string}[],
): Promise<void> {
  if (!entries.length) return;
  const mine = epoch;
  const response = await fetch(API, {
    method: 'POST',
    credentials: 'same-origin',
    cache: 'no-store',
    headers: {'Content-Type': 'application/json', 'X-CSRFToken': pageCsrf()},
    body: JSON.stringify({action, entries: entries.slice(0, 100)}),
  });
  if (!response.ok || response.redirected) {
    let error = 'The change could not be saved. Try again.';
    try {
      const data = await response.json();
      if (typeof data?.error === 'string' && data.error.trim()) error = data.error;
    } catch { /* keep fallback error */ }
    throw new Error(error);
  }
  const data = await response.json();
  if (mine !== epoch) return;
  const updated = data?.states && typeof data.states === 'object' ? data.states : {};
  setState({states: {...state.states, ...updated}});
}
