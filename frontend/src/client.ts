/* Shared browser connection mechanics (ADR 0084 standalone entry). Each caller
 * keeps its own authority, retry policy and lifecycle; this module never grants
 * or renews access. */
import {requestServiceProbe} from './service-health';

export type ClientError = Error & {status?: number; signedOut?: boolean};

export const sleep = (ms: number) => new Promise<void>(resolve => setTimeout(resolve, ms));

// The loaded bundle's file name, sent as X-Client-Version. It is logged at most;
// it grants nothing and changes no authorization.
const script = typeof document === 'undefined' ? null : document.currentScript as HTMLScriptElement | null;
export const clientVersion = (script?.src.match(/chat-[\w-]+\.js/) || ['development'])[0];

/* Django issues a new CSRF token at each sign-in, so a sign-in in another tab
 * leaves this page's token outdated. A same-origin unsafe request that the server rejects
 * with X-CSRF-Failure gets the current token from /csrf-token and is sent once more. The
 * middleware rejected it before any view ran, so the first attempt changed nothing. */
const UNSAFE = /^(POST|PUT|PATCH|DELETE)$/i;
let csrfFlight: Promise<string> | null = null;
function freshCsrf(send: typeof fetch): Promise<string> {
  if (!csrfFlight) {
    csrfFlight = (async () => {
      const response = await send('/csrf-token', {credentials: 'same-origin', cache: 'no-store'});
      const token = response.ok ? (await response.json().catch(() => ({}))).token : '';
      if (typeof token !== 'string' || !token) return '';
      document.querySelector('meta[name="platform-activity"]')?.setAttribute('content', token);
      document.querySelectorAll<HTMLInputElement>('input[name="csrfmiddlewaretoken"]').forEach(input => { input.value = token; });
      return token;
    })().finally(() => { csrfFlight = null; });
  }
  return csrfFlight;
}
if (typeof window !== 'undefined' && typeof window.fetch === 'function' && !window.__platformCsrfRetry) {
  window.__platformCsrfRetry = true;
  const send = window.fetch.bind(window);
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const response = await send(input, init);
    if (response.status !== 403 || response.headers.get('X-CSRF-Failure') !== '1' || input instanceof Request
        || !UNSAFE.test(init?.method || 'GET') || new URL(String(input), location.href).origin !== location.origin) return response;
    const token = await freshCsrf(send);
    if (!token) return response;
    const headers = new Headers(init?.headers);
    if (headers.has('X-Page-CSRFToken')) headers.set('X-Page-CSRFToken', token);
    else if (headers.has('X-CSRFToken')) headers.set('X-CSRFToken', token);
    const body = init?.body;
    if ((body instanceof FormData || body instanceof URLSearchParams) && body.has('csrfmiddlewaretoken')) body.set('csrfmiddlewaretoken', token);
    return send(input, {...init, headers, body});
  };
}

/** The page's CSRF token: the activity meta tag, else the form input. The cookie is HttpOnly. */
export const pageCsrf = () => (document.querySelector('meta[name="platform-activity"]') as HTMLMetaElement | null)?.content
  || (document.querySelector('input[name="csrfmiddlewaretoken"]') as HTMLInputElement | null)?.value || '';

export async function post<T = unknown>(url: string, token: string,
    {body = {}, keepalive = false, authorization = false, signal, onResponse}: {body?: unknown; keepalive?: boolean; authorization?: boolean; signal?: AbortSignal; onResponse?: (response: Response) => void} = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(url, {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': token, 'X-Client-Version': clientVersion},
      body: JSON.stringify(body),
      ...(keepalive ? {keepalive: true, signal: AbortSignal.timeout(2000)} : signal ? {signal} : {})});
  } catch (error) {
    if ((error as Error).name !== 'AbortError') requestServiceProbe();
    throw error;
  }
  if (response.status >= 500) requestServiceProbe();
  const json = (response.headers.get('Content-Type') || '').includes('application/json');
  const signedOut = response.status === 401 || response.redirected
    || (authorization && response.status >= 200 && response.status < 300 && !json);
  if (signedOut || !response.ok) {
    throw Object.assign(new Error(signedOut ? 'Your sign-in has ended. Reload this page and sign in again.' : 'Request failed.'),
      {status: signedOut ? 401 : response.status, signedOut}) as ClientError;
  }
  onResponse?.(response);
  return response.json();
}

/** CASA 5.2.1: the file picker's list of the types that a chat message or a room accepts. It is a hint only; the
 * server checks each file against the same fixed list (workspaces/upload_types.py EXTENSIONS). */
export const ATTACHMENT_ACCEPT = '.avif,.bmp,.css,.csv,.doc,.docx,.gif,.gz,.html,.ipynb,.jpeg,.jpg,.js,.json,.jsx,.log,.md,.odp,.ods,.odt,.pdf,.png,.ppt,.pptx,.py,.rtf,.sh,.sql,.svg,.tar,.tgz,.ts,.tsv,.tsx,.txt,.webp,.xls,.xlsx,.xml,.yaml,.yml,.zip';

/** ADR 0141: one attached file to the chat edge's spool; the answer is its record. */
export async function upload<T = unknown>(url: string, token: string, file: File, signal?: AbortSignal): Promise<T> {
  let response: Response;
  try {
    response = await fetch(url, {method: 'POST', credentials: 'same-origin', body: file,
      headers: {'X-CSRFToken': token, 'X-Client-Version': clientVersion, 'X-Attachment-Name': encodeURIComponent(file.name)},
      ...(signal ? {signal} : {})});
  } catch (error) {
    if ((error as Error).name !== 'AbortError') requestServiceProbe();
    throw error;
  }
  if (response.status >= 500) requestServiceProbe();
  const signedOut = response.status === 401 || response.redirected;
  if (signedOut || !response.ok) {
    const detail = response.status === 413 ? 'The file is larger than 64 MiB.' : response.status === 400 || response.status === 429 ? (await response.text().catch(() => '')) : '';
    throw Object.assign(new Error(signedOut ? 'Your sign-in has ended. Reload this page and sign in again.' : detail || 'The file was not accepted.'),
      {status: signedOut ? 401 : response.status, signedOut}) as ClientError;
  }
  return response.json();
}

export function singleFlight<A extends unknown[], T>(operation: (...args: A) => Promise<T>) {
  let pending: Promise<T> | null = null;
  return (...args: A): Promise<T> => {
    if (!pending) pending = Promise.resolve().then(() => operation(...args)).finally(() => { pending = null; });
    return pending;
  };
}

export async function retry<T>(operation: () => Promise<T>,
    {delay, active = () => true}: {delay: (error: ClientError, attempt: number) => number | null; active?: () => boolean}): Promise<T> {
  for (let attempt = 0; ; attempt++) {
    if (!active()) throw new DOMException('Connection attempt ended.', 'AbortError');
    try { return await operation(); }
    catch (error) {
      const ms = delay(error as ClientError, attempt);
      if (ms === null || !active()) throw error;
      await sleep(ms);
    }
  }
}
