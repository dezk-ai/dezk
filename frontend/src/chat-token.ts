/* Shared chat edge CSRF token across the chat controller and rooms shell.
 * Keeps switching between agents and rooms from repeating POST /chat/authorize
 * when a live token already exists in this tab. Cleared on 403, sign-out, and unload. */

import {pageCsrf, post, retry} from './client';

export type ChatAuthorization = {csrf: string; scope?: string};

let sharedChatToken = '';
let sharedFlight: Promise<ChatAuthorization> | null = null;
let sharedGen = 0;
let sharedSession = 0;
let sharedWaiters = new Set<() => void>();

export function getSharedChatToken(): string {
  return sharedChatToken;
}

export function setSharedChatToken(token: string): void {
  sharedChatToken = typeof token === 'string' ? token : '';
}

/** The sign-in or the page ends: an authorization in flight gives no token to anyone. */
export function clearSharedChatToken(): void {
  sharedGen++;
  sharedSession++;
  sharedChatToken = '';
  sharedFlight = null;
  sharedWaiters.clear();
}

/** The server refused `token`. A second refusal of a token that is already replaced changes nothing. */
export function rejectSharedChatToken(token: string): void {
  if (!token || token !== sharedChatToken) return;
  sharedGen++;
  sharedChatToken = '';
  sharedFlight = null;
}

export function sharedChatAuthorize(loader: () => Promise<ChatAuthorization>): Promise<ChatAuthorization> {
  if (sharedFlight) return sharedFlight;
  const gen = sharedGen, session = sharedSession;
  const flight = Promise.resolve().then(loader).then(result => {
    if (session !== sharedSession) throw new DOMException('Chat authorization ended.', 'AbortError');
    // A refusal came after this request started, so its result can be old: use the newer authorization.
    if (gen !== sharedGen) return sharedChatAuthorize(loader);
    if (typeof result.csrf === 'string' && result.csrf) sharedChatToken = result.csrf;
    return result;
  }).finally(() => {
    if (sharedFlight === flight) {
      sharedFlight = null;
      sharedWaiters.clear();
    }
  });
  sharedFlight = flight;
  return flight;
}

function browserTimeZone(): string {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch { return ''; }
}

export function authorizeChatToken(
  fallbackCsrf: string,
  {onWait, max429 = 10, max5xx = 20}: {onWait?: () => void; max429?: number; max5xx?: number} = {},
): Promise<ChatAuthorization> {
  if (onWait) sharedWaiters.add(onWait);
  const session = sharedSession;
  const zone = browserTimeZone();
  const body = zone ? {timezone: zone} : {};
  const notify = () => { for (const waiter of sharedWaiters) waiter(); };
  return sharedChatAuthorize(() => retry(
    () => post<ChatAuthorization>('/chat/authorize', pageCsrf() || fallbackCsrf, {authorization: true, body}),
    {
      // Stop retrying once clearSharedChatToken() runs (e.g. sign-out or teardown).
      active: () => session === sharedSession,
      delay: (error, attempts) => {
        if (error.status === 429 && attempts < max429) { notify(); return 1000; }
        if ((error.status || 0) >= 500 && attempts < max5xx) { notify(); return 3000; }
        return null;
      },
    },
  ));
}
