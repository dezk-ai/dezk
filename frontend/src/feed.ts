/* ADR 0178: when the conversation stream last delivered a byte, for the top bar's LIVE
 * and STALE states. The edge writes on every tick (0.5 s while a turn runs, 3 s when idle),
 * so a quiet stream means the updates on the page have stopped, not that nothing happened. */
import {useSyncExternalStore} from 'react';

export const STALE_MS = 10_000;
let last = 0;
const listeners = new Set<() => void>();

export function noteFeed(at = Date.now()) {
  const first = !last, gap = at - last;
  last = at;
  if (first) listeners.forEach(listener => listener());
  // The edge reports a change in a shorter gap at the stream's open (": changed").
  else if (gap >= STALE_MS) { noteChanged(); for (const topic of accountTopics()) noteAccount(topic, 'platform'); }
}

/* The time of the last byte, or 0 while no stream has delivered one on this page. */
export const feedAt = () => last;

/* While the stream says ": push", the edge tells the page when the member's rows
 * change (": changed"), so alerts, approvals and computer status refresh then and keep only
 * a slow safety-net timer. A reopened stream starts with ": changed" when the member changed
 * in the last 15 s, so a dropped connection costs no read; a gap of STALE_MS or more, or
 * ": poll" when the edge loses its listener, counts as a change. This is an application
 * lifecycle helper, not an authorization boundary: each refresh is an ordinary authenticated read. */
export const SAFETY_NET_MS = 120_000;
let pushed = false;
const changeListeners = new Set<() => void>();

export function notePush(state: 'push' | 'poll' | 'closed') {
  const was = pushed;
  pushed = state === 'push';
  if (was && state === 'poll') noteChanged();
}

export function noteChanged() {
  changeListeners.forEach(listener => listener());
}

/* True while change notices reach this page, so a poll may use its safety-net interval. */
export const pushing = () => pushed && Date.now() - last < STALE_MS;

/* Call `listener` after a change, at most once in `spacingMs`; a burst during a turn
 * becomes one call at the end of the spacing. Returns the unsubscribe function. */
export function onMemberChange(listener: () => void, spacingMs: number) {
  let at = -Infinity, timer: ReturnType<typeof setTimeout> | undefined;
  const run = () => { timer = undefined; at = performance.now(); listener(); };
  const changed = () => {
    if (timer !== undefined) return;
    const wait = at + spacingMs - performance.now();
    if (wait <= 0) run(); else timer = setTimeout(run, wait);
  };
  changeListeners.add(changed);
  return () => { changeListeners.delete(changed); clearTimeout(timer); };
}

export function useFeedStarted(): boolean {
  return useSyncExternalStore(listener => { listeners.add(listener); return () => listeners.delete(listener); },
    () => last > 0, () => false);
}

/* ADR 0225: control-plane surfaces read on ": account <topic> <scope>" while the stream says
 * ": push account" (the edge hears the publisher's heartbeat), and keep a 10-minute safety net.
 * A member notice reads at once; a company or platform notice after a random delay of up to
 * 30 s, so one change does not make every page read at the same time. Each surface reads at
 * most once a minute from notices. ": poll account", or a gap in the stream, reads each once.
 * An extension's surface reads on its own topic (docs/editions.md); a gap in the notices reads it too.
 * This is an application lifecycle helper, not an authorization boundary. */
export type AccountTopic = 'apps' | 'model' | 'rooms' | 'announcements' | 'approvals' | (string & {});
export const ACCOUNT_TOPICS: readonly AccountTopic[] = ['apps', 'model', 'rooms', 'announcements', 'approvals'];
/** Each topic that an extension's surface of this page reads on, then the open topics. */
const accountTopics = () => [...accountListeners.keys()].filter(topic => !ACCOUNT_TOPICS.includes(topic)).concat(ACCOUNT_TOPICS);
const SCOPES = ['member', 'company', 'platform'];
export const ACCOUNT_SAFETY_NET_MS = 600_000;
const ACCOUNT_SPREAD_MS = 30_000, ACCOUNT_SPACING_MS = 60_000;
let accountPushed = false;
const accountListeners = new Map<string, Set<(scope: string) => void>>();

export function noteAccountPush(on: boolean) {
  const was = accountPushed;
  accountPushed = on;
  if (was && !on) for (const topic of accountTopics()) noteAccount(topic, 'platform');
}

export function noteAccount(topic: string, scope: string) {
  if (SCOPES.includes(scope)) accountListeners.get(topic)?.forEach(listener => listener(scope));
}

/* True while control-plane notices reach this page. */
export const accountPushing = () => accountPushed && pushing();
/* A poll interval that becomes the safety net while control-plane notices reach this page. */
export const accountInterval = (ms: number) => () => accountPushing() ? ACCOUNT_SAFETY_NET_MS : ms;

/* Call `listener` after a notice for `topic`, at most once per `spacingMs`. Returns the unsubscribe function. */
export function onAccountChange(topic: AccountTopic, listener: () => void, spacingMs = ACCOUNT_SPACING_MS) {
  let at = -Infinity, timer: ReturnType<typeof setTimeout> | undefined;
  const run = () => { timer = undefined; at = performance.now(); listener(); };
  const changed = (scope: string) => {
    if (timer !== undefined) return;
    const spread = scope === 'member' ? 0 : Math.random() * ACCOUNT_SPREAD_MS;
    timer = setTimeout(run, Math.max(spread, at + spacingMs - performance.now()));
  };
  if (!accountListeners.has(topic)) accountListeners.set(topic, new Set());
  accountListeners.get(topic)!.add(changed);
  return () => { accountListeners.get(topic)!.delete(changed); clearTimeout(timer); };
}
