/* The last way this browser signed in to Dezk, offered as one button on the sign-in page.
 * It keeps only the method and the email or username, on this device, never a password, code or token.
 * The page asks the server nothing with it, so it reveals nothing about which accounts exist; the button
 * starts the normal sign-in, where every check still applies. This is a convenience, not a guard.
 * The owner (2026-12-18): the person chooses "Remember me on this device" on the sign-in page; without that
 * choice nothing is kept. The choice keeps the hint after sign-out and session end, so it is a cookie that only the
 * sign-in page path receives: CASA 6.6.1's Clear-Site-Data "storage" and the cookies that the server expires by name
 * leave it, and the server never reads it. "Forget this device" or clearing the choice removes it. */
// The stored method value that the server's sign-in method also uses. docs/editions.md: another method name is the
// sign-in of an extension; its `sign-in.option` entry reads it, and the open page offers nothing for it.
const METHOD = /^[a-z][a-z0-9_-]{0,31}$/;
export type SignInMethod = 'password' | (string & {});
export type LastSignIn = {method: SignInMethod; name: string};
// The cookie that holds the hint, and the stored item that carries the choice of one sign-in attempt from the sign-in
// page to the signed-in page, which cannot read a cookie of the sign-in path. The item is of this tab only, and a new
// sign-in page drops it unless a kept hint or a refused attempt of the same person restores it, so a choice that one
// person made and left never applies to the sign-in of the next.
const COOKIE = 'dezk_last_sign_in', CHOICE = 'dezk-remember-sign-in';
// About six months; each sign-in with the choice renews it.
const MAX_AGE = 183 * 86400;
export const isEmail = (name: string) => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(name);

function valid(value: unknown): value is LastSignIn {
  const item = value as LastSignIn | null;
  return !!item && typeof item === 'object' && typeof item.method === 'string' && METHOD.test(item.method) && typeof item.name === 'string'
    && item.name.length > 0 && item.name.length <= 254 && (item.method === 'password' || isEmail(item.name));
}
// The path of the sign-in page, from its address (the page's own path on the sign-in page).
const pathOf = (url: string) => {
  try { return new URL(url, location.href).pathname; } catch (_) { return '/accounts/login/'; }
};
function writeCookie(value: string, maxAge: number, loginUrl: string) {
  const secure = location.protocol === 'https:' ? '; Secure' : '';
  document.cookie = `${COOKIE}=${value}; Path=${pathOf(loginUrl)}; Max-Age=${maxAge}; SameSite=Strict${secure}`;
}
/** Whether the person chose to be remembered on this device in this sign-in attempt. */
export function rememberChosen() {
  try { return sessionStorage.getItem(CHOICE) === '1'; } catch (_) { return false; }
}
/** The sign-in page records the choice of this attempt; `forget` also removes the kept hint. */
export function chooseRemember(chosen: boolean, {forget = !chosen, loginUrl = location.pathname} = {}) {
  try {
    if (chosen) sessionStorage.setItem(CHOICE, '1');
    else sessionStorage.removeItem(CHOICE);
  } catch (_) { /* Storage may be off. */ }
  if (forget) forgetSignIn(loginUrl);
}
/** Remember a successful sign-in of this session when the person chose it; the signed-in page calls this with the
 * server's answer and the address of the sign-in page. */
export function rememberSignIn(method: unknown, name: unknown, loginUrl: string) {
  const value = {method, name};
  if (!rememberChosen() || !valid(value)) return;
  writeCookie(encodeURIComponent(JSON.stringify({method: value.method, name: value.name})), MAX_AGE, loginUrl);
}
/** The remembered sign-in; only the sign-in page can read it. */
export function lastSignIn(): LastSignIn | null {
  try {
    const raw = document.cookie.split('; ').find(part => part.startsWith(COOKIE + '='));
    const value = raw ? JSON.parse(decodeURIComponent(raw.slice(COOKIE.length + 1))) : null;
    return valid(value) ? {method: value.method, name: value.name} : null;
  } catch (_) {
    return null;
  }
}
export function forgetSignIn(loginUrl = location.pathname) {
  writeCookie('', 0, loginUrl);
}
