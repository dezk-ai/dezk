/* Shared chat edge CSRF token across the chat controller and rooms shell.
 * Keeps switching between agents and rooms from repeating POST /chat/authorize
 * when a live token already exists in this tab. Cleared on 403, sign-out, and unload. */

import {pageCsrf, post, retry} from './client';

export type ChatAuthorization = {csrf: string; scope?: string};

let sharedChatToken = '';
let sharedFlight: Promise<ChatAuthorization> | null = null;
let sharedGen = 0;

export function getSharedChatToken(): string {
  return sharedChatToken;
}

export function setSharedChatToken(token: string): void {
  sharedChatToken = typeof token === 'string' ? token : '';
}

export function clearSharedChatToken(): void {
  sharedGen++;
  sharedChatToken = '';
  sharedFlight = null;
}

export function sharedChatAuthorize(loader: () => Promise<ChatAuthorization>): Promise<ChatAuthorization> {
  if (sharedFlight) return sharedFlight;
  const gen = sharedGen;
  const flight = Promise.resolve().then(loader).then(result => {
    if (gen === sharedGen && typeof result.csrf === 'string' && result.csrf) {
      sharedChatToken = result.csrf;
    }
    return result;
  }).finally(() => {
    if (sharedFlight === flight) sharedFlight = null;
  });
  sharedFlight = flight;
  return flight;
}

export function authorizeChatToken(
  fallbackCsrf: string,
  {body = {}, onWait, max5xx = 10}: {body?: unknown; onWait?: () => void; max5xx?: number} = {},
): Promise<ChatAuthorization> {
  return sharedChatAuthorize(() => retry(
    () => post<ChatAuthorization>('/chat/authorize', pageCsrf() || fallbackCsrf, {authorization: true, body}),
    {
      delay: (error, attempts) => {
        if (error.status === 429 && attempts < 10) { onWait?.(); return 1000; }
        if ((error.status || 0) >= 500 && attempts < max5xx) { onWait?.(); return 3000; }
        return null;
      },
    },
  ));
}
