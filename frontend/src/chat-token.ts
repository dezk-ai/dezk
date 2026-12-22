/* Shared chat edge CSRF token across the chat controller and rooms shell.
 * Keeps switching between agents and rooms from repeating POST /chat/authorize
 * when a live token already exists in this tab. Cleared on 403, sign-out, and unload. */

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
