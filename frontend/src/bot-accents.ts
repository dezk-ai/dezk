import {useSyncExternalStore} from 'react';

/* ADR 0178 bot accents, 2026-10-20: each bot has one accent of a small fixed set.
 * The accent follows from the bot's id only, never its name and never chance:
 *  - Each id has a home accent, the FNV-1a hash of the id modulo the number of accents.
 *  - The member's own bot list, in the server's stable order, takes accents in turn: a bot keeps its
 *    home accent when no earlier bot in the list holds it, else it takes the next free accent.
 *    When every accent is in use, a new round starts, so up to five bots never share an accent.
 *  - A bot outside the member's list, such as a colleague's bot in a room, shows its home accent.
 * The same list on every device gives the same accents. This is presentation only. */
export const ACCENTS = ['olive', 'green', 'indigo', 'violet', 'rose'] as const;
export type Accent = typeof ACCENTS[number];

export function homeAccent(id: string): number {
  let hash = 0x811c9dc5;
  for (let index = 0; index < id.length; index++) hash = Math.imul(hash ^ id.charCodeAt(index), 0x01000193);
  return (hash >>> 0) % ACCENTS.length;
}

export function assignAccents(ids: readonly string[]): Map<string, Accent> {
  const result = new Map<string, Accent>();
  let used = new Set<number>();
  for (const id of ids) {
    if (result.has(id)) continue;
    if (used.size === ACCENTS.length) used = new Set();
    let slot = homeAccent(id);
    while (used.has(slot)) slot = (slot + 1) % ACCENTS.length;
    used.add(slot);
    result.set(id, ACCENTS[slot]);
  }
  return result;
}

let assigned = new Map<string, Accent>(), key = '';
const listeners = new Set<() => void>();

/** The bot list calls this with the member's bots in the server's order. */
export function setAccentBots(ids: readonly string[]) {
  const next = ids.join(' ');
  if (next === key) return;
  key = next;
  assigned = assignAccents(ids);
  // The list renders with the new map at once; other views (rooms) re-render after this render.
  queueMicrotask(() => { for (const listener of listeners) listener(); });
}

export function accentOf(id: string): Accent {
  return assigned.get(id) ?? ACCENTS[homeAccent(id)];
}

const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; };
/** Re-renders the caller when the member's bot list changes the accents. */
export function useAccents(): (id: string) => Accent {
  useSyncExternalStore(subscribe, () => key);
  return accentOf;
}
