/* Whether a bot turn is running in the open conversation, and when one last
 * ran. Polls that only matter during a turn (write approvals, the bot's
 * screen) run quickly then and slowly otherwise (GUI sweep: one idle tab
 * made about 1,000 requests in 30 minutes). */
const listeners = new Set<(active: boolean) => void>();
let active = false, lastActive = 0;

export function setTurnActive(next: boolean) {
  if (next) lastActive = Date.now();
  if (next === active) return;
  active = next;
  if (!next) lastActive = Date.now();
  listeners.forEach(listener => listener(next));
}

/** True while a turn runs, and for a short while after one ends. */
export function turnRecentlyActive(withinMs = 60_000) {
  return active || Date.now() - lastActive < withinMs;
}

export function subscribeTurnActive(listener: (active: boolean) => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}
