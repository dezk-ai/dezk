/* Files session authorization, status poll subscription, and top-bar computer chip bindings. */
import {useEffect, useMemo} from 'react';
import {post} from '../client';
import {
  checkComputer, FILES_VIEWS, markComputerUnavailable, setComputerSession, UNAVAILABLE, useComputer, watchComputer,
  type ComputerState,
} from '../computer-state';
import {onScreen} from '../polling';
import {
  checkTree, clearGeneration, endRefreshWait, isHomePending, isRefreshWaiting, list, refresh, RESTARTED,
  startFromFiles, stopHomeRetry,
} from './listing';
import {getState, getWantHome, reset, resolveStatusWaiters, set, setWantHome, useFiles} from './store';
import {observeActive} from './tabs';
import {fresh, type State, type Status} from './types';

const unavailable = UNAVAILABLE;

// Set while a Files session holds its page token: authorize the session again after a 401 or 403.
let reauthorize: (() => void) | null = null;

/* The status poll is the one poll of computer-state.ts. It sends the session's current
 * CSRF token, so a new authorization applies at once, and it pauses while the session is authorized again. */
setComputerSession({
  csrf: () => getState().csrf,
  paused: () => getState().authorizing || getState().signIn,
  reauthorize: () => {if (!reauthorize) return false; reauthorize(); return true;},
});

export function reauthorizeSession() {reauthorize?.();}

// The owner (2026-10-19): when Files first shows after the page loads, it starts a stopped computer
// itself, once. A computer that sleeps later in the same page waits for a click or Refresh.
// `viewFirst` marks the first status after a Files view opens; the top bar chip never starts it.
let autoStarted = false, viewFirst = false;

function onStatus(value: Status) {
  const filesShown = !document.hidden && onScreen(FILES_VIEWS);
  const state = getState();
  const listed = state.generation, first = viewFirst && filesShown, recovering = Boolean(state.notice) || isHomePending();
  if (first) viewFirst = false;
  set({status: value});
  if (value.state !== 'awake') {
    // The owner (2026-10-21): a visible tree that lost the computer, for example while the
    // service restarts or stops, lists the home folder again once the computer is awake.
    // This also covers an empty tree and a start from outside Files.
    if ((value.state === 'asleep' || value.state === 'starting' || listed !== null || recovering) && filesShown) setWantHome(true);
    stopHomeRetry();
    reset('');
  } else if (listed !== null && listed !== value.generation) {
    // The owner (2026-10-21): a changed generation while the computer is awake clears the old
    // tree and its tabs and lists the new generation without a Refresh.
    if (document.hidden) {stopHomeRetry(); reset('');}
    else {
      console.info('Files: the computer generation changed; listing again.');
      stopHomeRetry();
      clearGeneration(RESTARTED);
      void refresh();
    }
  }
  // The owner (2026-10-19): a computer that Files started lists its home folder once it is awake.
  // After a hidden tab, Files still waits for Refresh (ADR 0185); refresh() waits for its own status read.
  if (value.state === 'awake') {void observeActive(); void checkTree();}
  const nowState = getState();
  if (value.state === 'awake' && getWantHome() && !isRefreshWaiting() && nowState.csrf && filesShown && nowState.generation === null && !nowState.folders['']) {
    setWantHome(false);
    void list('', false, true);
  }
  if (value.state === 'asleep' && first && !autoStarted) {
    autoStarted = true;
    startFromFiles();
  }
  resolveStatusWaiters();
}

let users = 0, stopSession: (() => void) | null = null, firstAuthorizing = false;
type Authorization = {csrf: string; eligibility_pending?: boolean};
const AUTHORIZED_FAILED = 'File access could not be authorized. Reload and try again.';
/* A 5xx, a timeout or no answer means that the computer's host is down, not that access was
 * refused. The page says so and keeps trying while it is shown. */
const COMPUTER_DOWN = 'Your computer is not available right now. The page tries again shortly.';
const hostDown = (exc: unknown) => {
  const status = (exc as {status?: unknown} | null)?.status;
  if (typeof status === 'number') return status >= 500;
  // fetch rejects with TypeError when nothing answers; a timeout aborts the request.
  return exc instanceof TypeError || ['AbortError', 'TimeoutError'].includes((exc as Error | null)?.name ?? '');
};

/* A 401 or 403 from the Files edge means that the session's login or CSRF token is no longer
 * current, for example after the sign-in ended and the member signed in again. The session is
 * authorized again, then its status is read, after 0, 1, 3 and 8 seconds, then every 15 seconds.
 * Right after a new sign-in the server can answer `eligibility_pending` until the node holds the
 * login, and that can take minutes. The retries run only while the page is visible: a hidden page
 * pauses them, and showing or focusing the page tries again at once. After 10 minutes of visible
 * waiting, a still refused login makes the page say that the sign-in changed. The edge checks every
 * request; these retries grant nothing. */
const AUTHORIZE_DELAYS = [1000, 3000, 8000];
const SLOW_DELAY = 15000, AUTHORIZE_WAIT = 10 * 60000;
const authorized = (value: Authorization) => typeof value.csrf === 'string' && Boolean(value.csrf) && value.csrf.length <= 256;
const refusedSignIn = (exc: unknown) => [401, 403].includes((exc as {status?: unknown} | null)?.status as number);

/* Waits for the delay while the page is visible. A hidden page stops the wait; when the page is shown
 * or focused again the wait ends at once. The result is how long the page was hidden. */
function visibleWait(ms: number, signal: {stop?: () => void}) {
  return new Promise<number>(resolve => {
    let timer: ReturnType<typeof setTimeout> | undefined, hiddenAt = document.hidden ? performance.now() : 0;
    const done = () => {
      clearTimeout(timer); document.removeEventListener('visibilitychange', change); window.removeEventListener('focus', wake);
      signal.stop = undefined; resolve(hiddenAt ? performance.now() - hiddenAt : 0);
    };
    const wake = () => {if (!document.hidden) done();};
    const change = () => {
      if (!document.hidden) {done(); return;}
      clearTimeout(timer); timer = undefined;
      if (!hiddenAt) hiddenAt = performance.now();
    };
    document.addEventListener('visibilitychange', change);
    window.addEventListener('focus', wake);
    signal.stop = done;
    if (!hiddenAt) timer = setTimeout(done, ms);
  });
}

function startSession(pageToken: string) {
  const request = new AbortController(), waiting: {stop?: () => void} = {};
  let live = true, unsubscribe: (() => void) | null = null, serial = 0;
  set(fresh());
  const timeout = setTimeout(() => request.abort(), 15000);
  const again = async (error = '') => {
    const mine = ++serial, current = () => live && mine === serial;
    waiting.stop?.();
    let attempt = 0, deadline = performance.now() + AUTHORIZE_WAIT;
    set({authorizing: true, waitingSignIn: false, signIn: false, error});
    if (unsubscribe) markComputerUnavailable(); else onStatus(unavailable);
    for (;;) {
      let pending = false, signIn = false, down = false;
      try {
        const value = await post<Authorization>('/desktop/authorize', pageToken, {signal: AbortSignal.timeout(15000)});
        if (!current()) return;
        if (!authorized(value)) throw new Error();
        pending = value.eligibility_pending === true;
        set({csrf: value.csrf});
        await post<Status>('/workspace/files/status', value.csrf, {signal: AbortSignal.timeout(5000)});
        if (!current()) return;
        console.info('Files: the session was authorized again.');
        set({authorizing: false, waitingSignIn: false, error: ''});
        if (unsubscribe) checkComputer(); else {setWantHome(true); unsubscribe = watchComputer(onStatus);}
        return;
      } catch (exc) {
        if (!current()) return;
        signIn = refusedSignIn(exc) || pending;
        down = !signIn && hostDown(exc);
      }
      // A down host is no refusal: it gets no deadline, and the page says why it waits.
      if (down) set({error: COMPUTER_DOWN});
      else if (performance.now() >= deadline) {
        console.warn(`Files: the session could not be authorized again (${signIn ? 'sign-in' : 'unavailable'}).`);
        set({authorizing: false, waitingSignIn: false, signIn, error: signIn ? '' : AUTHORIZED_FAILED});
        return;
      }
      if (signIn && !getState().waitingSignIn) set({waitingSignIn: true});
      deadline += await visibleWait(AUTHORIZE_DELAYS[attempt++] ?? SLOW_DELAY, waiting);
      if (!current()) return;
    }
  };
  reauthorize = () => {if (live) void again();};
  firstAuthorizing = true;
  void post<Authorization>('/desktop/authorize', pageToken, {signal: request.signal}).then(value => {
    if (!live) return;
    if (!authorized(value)) throw new Error();
    set({csrf: value.csrf});
    setWantHome(true);
    unsubscribe = watchComputer(onStatus);
  }).catch(exc => {
    if (!live) return;
    if (refusedSignIn(exc)) set({status: unavailable, signIn: true});
    else if (hostDown(exc)) void again(COMPUTER_DOWN);
    else set({status: unavailable, error: AUTHORIZED_FAILED});
  }).finally(() => {clearTimeout(timeout); if (live) firstAuthorizing = false;});
  return () => {
    firstAuthorizing = false;
    // A Refresh that waits for a status of this session ends with it.
    endRefreshWait();
    resolveStatusWaiters();
    live = false; setWantHome(false); reauthorize = null; waiting.stop?.(); stopHomeRetry(); request.abort(); clearTimeout(timeout);
    unsubscribe?.(); reset(); set(fresh());
  };
}

/* The rail tree, every Files pane and the top bar computer chip share one session; the last
 * to close clears it. `view` marks a Files view. When the chip keeps the session after the last
 * Files view closes, the listings and open files are cleared as before, and the next Files view
 * lists the home folder again. A session whose authorization failed before any Files view
 * opened is started again for that view, so Files shows its own result. */
let views = 0, sessionToken = '';
export function useFilesSession(pageToken: string, view = true) {
  useEffect(() => {
    sessionToken = pageToken;
    if (view && !views++) viewFirst = true;
    if (!users++) stopSession = startSession(pageToken);
    else if (view && views === 1) {
      const state = getState();
      if (!state.csrf && !state.authorizing && !firstAuthorizing) {stopSession?.(); stopSession = startSession(pageToken);}
      else {setWantHome(true); checkComputer();}
    }
    return () => {
      if (view && !--views) {viewFirst = false; setWantHome(false); endRefreshWait(); stopHomeRetry(); reset();}
      if (!--users) {stopSession?.(); stopSession = null;}
    };
  }, [pageToken, view]);
}

/* The top bar computer chip (owner, 2026-10-23): it joins the Files session, so the one status
 * poll runs and a refused sign-in is authorized again, and it starts the computer as Files does. */
export type ComputerSnapshot = ComputerState & Pick<State, 'authorizing' | 'signIn' | 'error' | 'csrf'>;
export function useComputerSnapshot(pageToken: string): ComputerSnapshot {
  useFilesSession(pageToken, false);
  const computer = useComputer(), files = useFiles();
  return useMemo(() => ({...computer, authorizing: files.authorizing, signIn: files.signIn, error: files.error, csrf: files.csrf}), [computer, files]);
}

export const startComputerFromChip = startFromFiles;

/* A session whose first authorization failed asks again when the member selects the chip. */
export function retryComputerSession() {
  const state = getState();
  if (!users || state.csrf || state.authorizing || firstAuthorizing || !sessionToken) return;
  stopSession?.(); stopSession = startSession(sessionToken);
}

export const offClick = (s: State, c: ComputerState) => s.status?.state === 'asleep' && !c.starting && !c.maintenance ? startFromFiles : undefined;
