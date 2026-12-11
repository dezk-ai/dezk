/* The last way this browser signed in to Dezk, offered as one button on the sign-in page.
 * It keeps only the method and the email or username, on this device, never a password, code or token.
 * The page asks the server nothing with it, so it reveals nothing about which accounts exist; the button
 * starts the normal sign-in, where every check still applies. This is a convenience, not a guard.
 * CASA 6.6.1: it goes with every other stored item when the session ends (sign-out, expiry or an administrator). */
// The stored method value that the server's sign-in method also uses. docs/editions.md: another method name is the
// sign-in of an extension; its `sign-in.option` entry reads it, and the open page offers nothing for it.
const METHOD = /^[a-z][a-z0-9_-]{0,31}$/;
export type SignInMethod = 'password' | (string & {});
export type LastSignIn = {method: SignInMethod; name: string};
const KEY = 'dezk-last-sign-in';
export const isEmail = (name: string) => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(name);

function valid(value: unknown): value is LastSignIn {
  const item = value as LastSignIn | null;
  return !!item && typeof item === 'object' && typeof item.method === 'string' && METHOD.test(item.method) && typeof item.name === 'string'
    && item.name.length > 0 && item.name.length <= 254 && (item.method === 'password' || isEmail(item.name));
}
/** Remember a successful sign-in of this session; the signed-in page calls this with the server's answer. */
export function rememberSignIn(method: unknown, name: unknown) {
  const value = {method, name};
  if (!valid(value)) return;
  try { localStorage.setItem(KEY, JSON.stringify({method: value.method, name: value.name})); } catch (_) { /* Storage may be off. */ }
}
export function lastSignIn(): LastSignIn | null {
  try {
    const value = JSON.parse(localStorage.getItem(KEY) || 'null');
    return valid(value) ? {method: value.method, name: value.name} : null;
  } catch (_) {
    return null;
  }
}
export function forgetSignIn() {
  try { localStorage.removeItem(KEY); } catch (_) { /* Storage may be off. */ }
}
