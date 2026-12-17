/* Shared chat edge CSRF token across the chat controller and rooms shell.
 * Keeps switching between agents and rooms from repeating POST /chat/authorize
 * when a live token already exists in this tab. Cleared on 403, sign-out, and unload. */

let sharedChatToken = '';

export function getSharedChatToken(): string {
  return sharedChatToken;
}

export function setSharedChatToken(token: string): void {
  sharedChatToken = typeof token === 'string' ? token : '';
}

export function clearSharedChatToken(): void {
  sharedChatToken = '';
}
