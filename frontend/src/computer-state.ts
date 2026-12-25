/* The one controller for the state of the member's own computer in this window.
 * Files, the top bar computer chip, the first keystroke start, /remember, /memory, the notes and
 * skills views, and the assistant skills notice read the state here and start the computer here.
 * It has one status poll, one start request at a time, and one wait for an awake computer.
 * The poll asks every 15 s while only the chip shows, every 5 s while a Files view shows or a
 * start waits, and every 2 s while a command waits for the computer. A hidden page or a lost
 * connection pauses it, except while a command waits, because that wait has its own time limit.
 * This is an application convenience, not a guard: the edge and the host check every status read
 * and every start, and the page grants nothing. It adds no server route. It does not cover the
 * restart, repair, and reset requests of vm-recovery.tsx; it only reads their running mode. */
import {useSyncExternalStore} from 'react';
import {pageCsrf, post} from './client';
import {subscribeServiceHealth} from './service-health';
import {onScreen} from './polling';
import {onMemberChange, pushing, SAFETY_NET_MS} from './feed';
import {MAINTENANCE_EVENT, runningRecovery, type RecoveryMode} from './vm-recovery';

/* `notes` and `skills` are the image features workspace-notes-v1 and workspace-skills-v1. */
/* `starting` is a start in progress, from this window or elsewhere; it is not an error. */
export type ComputerStatus = {state: 'awake' | 'asleep' | 'starting' | 'unavailable'; generation?: number | null;
  upload?: boolean; manage?: boolean; notes?: boolean; skills?: boolean; stream?: boolean; image?: string | null};
/* `startingSince` is when the status first said `starting` in this window; the chip reports a start that runs too long. */
export type ComputerState = {status: ComputerStatus | null; starting: boolean; startError: string; maintenance: RecoveryMode | null;
  startingSince: number | null; updated: boolean};
/* The Files session lends its page token to the poll; a refused token is authorized again there. */
export type ComputerSession = {csrf: () => string; paused: () => boolean; reauthorize: () => boolean};
/** A refused or failed status read or start; `status` is the HTTP status, or 0 when nothing answered. */
export class ComputerRequestError extends Error {
  constructor(readonly status: number) {super(`The computer request failed (HTTP ${status || 'none'}).`);}
}

// The Files views: the rail tree and the Files panes. The chip joins them for the poll.
export const FILES_VIEWS = '.pane-files, #rail-files';
const VISIBLE = FILES_VIEWS + ', #computer-chip';
export const CHIP_POLL_MS = 15000, VIEW_POLL_MS = 5000, WAIT_POLL_MS = 2000;
// A start that has not ended after this time is reported as not started in time.
export const START_WAIT_MS = 180000;
export const UNAVAILABLE: ComputerStatus = {state: 'unavailable', generation: null};
export const START_LATE = 'Your computer did not start in time.';
export const START_FAILED = 'Your computer did not start.';

/* A release can move the computer to a new system image, usually for security updates.
 * The awake status names the image (an opaque value). When it differs from the one that this browser
 * saw before, the member is told once that the computer was updated, until they close the notice.
 * The first image seen only is stored. This is a notice; it decides nothing. */
const IMAGE_KEY = 'computer-image', UPDATED_KEY = 'computer-updated';
function stored(key: string) {try {return localStorage.getItem(key);} catch {return null;}}
function store(key: string, value: string | null) {
  try {if (value === null) localStorage.removeItem(key); else localStorage.setItem(key, value);} catch {/* Private mode keeps no notice. */}
}
export const COMPUTER_UPDATED = 'Your computer was updated when it last started, usually for security fixes. '
  + 'Your files, browser and agent data are kept. Programs that you installed yourself in the system are removed.';
function noteImage(image: unknown) {
  if (typeof image !== 'string' || !/^[0-9a-f]{16}$/.test(image)) return;
  const before = stored(IMAGE_KEY);
  if (before === image) return;
  store(IMAGE_KEY, image);
  if (before) {store(UPDATED_KEY, '1'); change({updated: true});}
}
export function dismissComputerUpdate() {store(UPDATED_KEY, null); change({updated: false});}

let current: ComputerState = {status: null, starting: false, startError: '', maintenance: runningRecovery(), startingSince: null,
  updated: stored(UPDATED_KEY) === '1'};
const changes = new Set<() => void>();
function change(values: Partial<ComputerState>) {
  current = {...current, ...values};
  for (const changed of changes) changed();
}
export const computerState = () => current;
export function subscribeComputer(listener: () => void) {
  changes.add(listener);
  return () => {changes.delete(listener);};
}
export const useComputer = () => useSyncExternalStore(subscribeComputer, computerState, computerState);

/* The Files token from the desktop authorization, for a window without a Files session and for the
 * notes and skills routes. `fresh` drops a refused token first. */
let token: Promise<string> | null = null;
export function filesToken(fresh = false): Promise<string> {
  if (fresh) token = null;
  else if (token) return token;
  else {
    const own = session?.csrf() || '';
    if (own && !session!.paused()) return Promise.resolve(own);
  }
  token ??= post<{csrf: string}>('/desktop/authorize', pageCsrf()).then(value => {
    if (typeof value.csrf !== 'string' || !value.csrf || value.csrf.length > 256) throw new Error();
    return value.csrf;
  }).catch(error => {token = null; throw error;});
  return token;
}
let session: ComputerSession | null = null;
export function setComputerSession(value: ComputerSession | null) {session = value; token = null;}

/* One POST to a Files status or start route. A session token that the edge refuses is authorized
 * again by the session; the own Files token takes one fresh token after a 403, as the notes did. */
async function send(url: string, signal: AbortSignal, poll = false): Promise<{value: ComputerStatus; lost: boolean}> {
  const own = session?.csrf() || '';
  if (own && !session!.paused()) {
    try {
      return {value: await post<ComputerStatus>(url, own, {signal}), lost: false};
    } catch (exc) {
      const code = (exc as {status?: unknown} | null)?.status;
      if (poll && (code === 401 || code === 403) && session!.reauthorize()) return {value: UNAVAILABLE, lost: true};
      throw new ComputerRequestError(typeof code === 'number' ? code : 0);
    }
  }
  for (const fresh of [false, true]) {
    let csrf: string;
    try {csrf = await filesToken(fresh);} catch {throw new ComputerRequestError(403);}
    try {
      return {value: await post<ComputerStatus>(url, csrf, {signal}), lost: false};
    } catch (exc) {
      const code = (exc as {status?: unknown} | null)?.status;
      if (code === 403 && !fresh) continue;
      throw new ComputerRequestError(typeof code === 'number' ? code : 0);
    }
  }
  throw new ComputerRequestError(403);
}
const valid = (value: unknown): value is ComputerStatus => !!value && typeof (value as ComputerStatus).state === 'string';

/* The views that use the poll (Files and its chip) and the commands that wait for an awake computer. */
const watchers = new Set<(value: ComputerStatus) => void>();
const waiters = new Set<(awake: boolean) => void>();
const active = () => watchers.size > 0 || waiters.size > 0;
let timer: ReturnType<typeof setTimeout> | null = null, inflight: Promise<ComputerStatus> | null = null;
let abort: AbortController | null = null, epoch = 0, readAt = -Infinity;
let serviceLost = false, browserOffline = false, stopEvents: (() => void) | null = null;
// When the host accepted this page's start, and whether the status since read it as starting.
let startAcceptedAt: number | null = null, startSawStarting = false;
/* An accepted start is a queued wake, off until its boot begins; the host refuses one that has not booted in
 * FILES_START_SECONDS (120 s, workspaces/workspace_file_contract.py). Still off after this, it did not start. */
export const START_QUEUE_MS = 125000;

function publish(value: ComputerStatus) {
  // A status that cannot be read keeps the start time, so a lost read does not restart the time limit.
  const startingSince = value.state === 'starting' ? current.startingSince ?? performance.now()
    : value.state === 'unavailable' ? current.startingSince : null;
  if (value.state === 'awake') {
    noteImage(value.image);
    if (startTimer !== null) {clearTimeout(startTimer); startTimer = null;}
    change({status: value, starting: false, startError: '', startingSince});
  } else if (value.state === 'asleep' && !current.maintenance
             && (current.status?.state === 'starting' || current.starting && (startSawStarting
                 || startAcceptedAt !== null && performance.now() - startAcceptedAt >= START_QUEUE_MS))) {
    // A start that was accepted and then is off again did not boot (a readiness timeout, say). The status
    // has no failed value: off after starting, or still off START_QUEUE_MS after the accepted start, is the
    // failed boot. The chip then opens Manage computer, not one more start.
    startAcceptedAt = null; startSawStarting = false;
    if (startTimer !== null) {clearTimeout(startTimer); startTimer = null;}
    change({status: value, starting: false, startError: START_FAILED, startingSince});
  } else {
    // A read that could not answer in between (an unavailable status) does not hide the boot that was read.
    if (current.starting && value.state === 'starting') startSawStarting = true;
    change({status: value, startingSince});
  }
  for (const watcher of [...watchers]) watcher(value);
  if (value.state === 'awake') for (const waiter of [...waiters]) waiter(true);
}
// While the stream pushes the member's changes, the chip reads on a change and its timer is a safety net.
// A read that failed gives no state to keep, so the next read does not wait for the safety net.
export const pollDelay = () => waiters.size ? WAIT_POLL_MS
  : current.starting || current.status?.state === 'starting' || onScreen(FILES_VIEWS) ? VIEW_POLL_MS
  : pushing() && current.status?.state !== 'unavailable' ? SAFETY_NET_MS : CHIP_POLL_MS;
// One timer: a direct check (service health, visibility, online, a wait) never starts a second chain.
function schedule(ms: number) {
  if (timer !== null) clearTimeout(timer);
  timer = active() ? setTimeout(() => {timer = null; void tick();}, ms) : null;
}
/* One status request at a time. A direct read joins the request that is running, and every
 * answer moves the next poll, so a read never adds a second chain of requests. */
function request(): Promise<ComputerStatus> {
  if (inflight) return inflight;
  const mine = epoch, controller = new AbortController();
  abort = controller;
  const timeout = setTimeout(() => controller.abort(), 5000);
  let lost = false, running: Promise<ComputerStatus> | null = null;
  running = (async () => {
    try {
      const answer = await send('/workspace/files/status', controller.signal, true);
      lost = answer.lost;
      const value = lost ? UNAVAILABLE : valid(answer.value) ? answer.value : UNAVAILABLE;
      if (mine === epoch && !lost) {readAt = performance.now(); publish(value);}
      return value;
    } catch (exc) {
      if (mine === epoch) publish(UNAVAILABLE);
      throw exc;
    } finally {
      clearTimeout(timeout);
      if (abort === controller) abort = null;
      if (inflight === running) inflight = null;
      if (!lost && mine === epoch) schedule(pollDelay());
    }
  })();
  inflight = running;
  return inflight;
}
async function tick() {
  // A new authorization of the Files session resumes the poll when it ends; after a refused
  // sign-in only Refresh or Reload asks again. A waiting command reads with its own token.
  if (!active() || inflight || !waiters.size && session?.paused()) return;
  // A start that this page sent is read on until it ends (awake, did not start, or the start time limit),
  // also while no Files view or chip is on screen, so a failed boot shows when the member looks again.
  if (serviceLost || browserOffline || !waiters.size && !current.starting && !onScreen(VISIBLE)) {
    readAt = -Infinity;
    publish(UNAVAILABLE);
    if (!document.hidden || waiters.size) schedule(VIEW_POLL_MS);
    return;
  }
  await request().catch(() => undefined);
}
function invalidate(announce = true) {
  epoch++; abort?.abort(); abort = null; inflight = null; readAt = -Infinity;
  if (timer !== null) clearTimeout(timer);
  timer = null;
  if (announce) publish(UNAVAILABLE);
}
function activate() {
  if (stopEvents) return;
  const visibility = () => {if (!document.hidden) void tick(); else if (!waiters.size && !current.starting) invalidate();};
  const offline = () => {browserOffline = true; invalidate();};
  const online = () => {browserOffline = false; void tick();};
  const signedOut = () => {serviceLost = true; invalidate();};
  browserOffline = !navigator.onLine;
  const stopHealth = subscribeServiceHealth(lost => {serviceLost = lost; if (lost) invalidate(); else void tick();});
  const stopChange = onMemberChange(checkComputer, VIEW_POLL_MS);
  document.addEventListener('visibilitychange', visibility);
  window.addEventListener('offline', offline); window.addEventListener('online', online);
  window.addEventListener('platform-signed-out', signedOut);
  stopEvents = () => {
    stopHealth(); stopChange();
    document.removeEventListener('visibilitychange', visibility);
    window.removeEventListener('offline', offline); window.removeEventListener('online', online);
    window.removeEventListener('platform-signed-out', signedOut);
  };
}
function deactivate() {
  if (active() || !stopEvents) return;
  invalidate(false); stopEvents(); stopEvents = null;
}

/** The poll for a view of the computer (Files and the chip). It asks while one view is subscribed. */
export function watchComputer(listener: (value: ComputerStatus) => void) {
  watchers.add(listener);
  if (watchers.size === 1) {activate(); void tick();}
  return () => {watchers.delete(listener); deactivate();};
}
/** Read the status now when the poll runs: after a change, a 409, or when a Files view opens. */
export function checkComputer() {
  if (!active()) return;
  if (timer !== null) clearTimeout(timer);
  timer = null;
  void tick();
}
/** The chip reads the status again when it shows, unless a read answered in the last five seconds. True when it asked. */
export function checkComputerSoon() {
  if (!active() || inflight || performance.now() - readAt < 5000) return false;
  checkComputer();
  // A paused Files session starts no read, so the chip must not wait for one.
  return inflight !== null;
}
/** The first read, when a chip first shows before any read happened; never a second read. */
export function checkComputerFirst() {
  if (!active() || inflight || readAt !== -Infinity) return false;
  checkComputer();
  return inflight !== null;
}
/** One status read for a command or a view; it joins a running read. `unavailable` when it fails. */
export async function readComputer(): Promise<ComputerStatus> {
  try {return await request();} catch {return UNAVAILABLE;}
}
/** The same read; a failure throws ComputerRequestError, for views that name the failure. */
export const requestComputer = () => request();
/** Publish an unavailable computer, for example while the Files session is authorized again. */
export const markComputerUnavailable = () => publish(UNAVAILABLE);

/** True when the poll sees the computer awake before `timeoutMs`; false on the time limit or `signal`. */
export function waitUntilAwake(timeoutMs: number, signal?: AbortSignal): Promise<boolean> {
  if (current.status?.state === 'awake' && !current.starting) return Promise.resolve(true);
  if (signal?.aborted) return Promise.resolve(false);
  return new Promise<boolean>(resolve => {
    const done = (awake: boolean) => {
      if (!waiters.delete(done)) return;
      clearTimeout(limit); signal?.removeEventListener('abort', aborted);
      deactivate();
      resolve(awake);
    };
    const aborted = () => done(false);
    const limit = setTimeout(aborted, timeoutMs);
    signal?.addEventListener('abort', aborted, {once: true});
    waiters.add(done);
    activate();
    if (!inflight) schedule(WAIT_POLL_MS);
  });
}

/* One start of the member's computer through the Files start route ("Server start route",
 * 2026-10-19). It opens no desktop and takes no desktop control slot. A start that is sent or
 * that waits for an awake computer is not sent again. A refusal ends the start with its reason. */
let starting: Promise<ComputerStatus> | null = null, startTimer: ReturnType<typeof setTimeout> | null = null;
const refusal = (status: number) => status === 429 ? 'Your computer is busy.' : START_FAILED;
function startEnded(startError: string) {
  if (startTimer !== null) clearTimeout(startTimer);
  startTimer = null;
  change({starting: false, startError});
}
/** Start the computer. It resolves with the answer (awake, or a start that runs) and throws ComputerRequestError when refused. */
export function startComputer({again = false, quietSignIn = false} = {}): Promise<ComputerStatus> {
  if (starting) return starting;
  if (current.starting && !again) return Promise.resolve(current.status?.state === 'awake' ? current.status : UNAVAILABLE);
  startAcceptedAt = null; startSawStarting = false;
  change({starting: true, startError: ''});
  const running = (async () => {
    try {
      const {value} = await send('/workspace/files/start', AbortSignal.timeout(30000));
      if (!current.starting) return value;
      if (valid(value) && value.state === 'awake') {publish(value); return value;}
      startAcceptedAt = performance.now();
      if (startTimer !== null) clearTimeout(startTimer);
      startTimer = setTimeout(() => {startTimer = null; if (current.starting) startEnded(START_LATE);}, START_WAIT_MS);
      return valid(value) ? value : UNAVAILABLE;
    } catch (exc) {
      const error = exc instanceof ComputerRequestError ? exc : new ComputerRequestError(0);
      // A sign-in start keeps showing Starting while the edge does not yet hold the new session.
      if (current.starting && !(quietSignIn && signInPending(error.status))) startEnded(refusal(error.status));
      throw error;
    } finally {
      starting = null;
      checkComputer();
    }
  })();
  starting = running;
  return running;
}

/* The start after a fresh sign-in. Right after a sign-in the Files edge can refuse with
 * 401 or 403 until it holds the new session (2026-11-02: 403 no-session), or 503 while
 * the edge or node authority catches up, so a refused start is tried again after 1, 3 and
 * 8 seconds, then every 15 seconds, for up to 10 minutes, as the Files session waits for
 * a new sign-in; the chip shows Starting meanwhile. Any other refusal, or the time limit,
 * ends the start with its reason. Every attempt is checked by the edge; the retries grant nothing. */
const signInPending = (status: number) => status === 401 || status === 403 || status === 503;
export const SIGN_IN_START_DELAYS = [1000, 3000, 8000], SIGN_IN_START_SLOW = 15000, SIGN_IN_START_WAIT = 10 * 60000;
export async function startComputerAfterSignIn() {
  const deadline = performance.now() + SIGN_IN_START_WAIT;
  for (let attempt = 0; ; attempt++) {
    try {
      await startComputer({again: attempt > 0, quietSignIn: true});
      return;
    } catch (exc) {
      const status = exc instanceof ComputerRequestError ? exc.status : 0;
      if (!signInPending(status)) return;
      if (performance.now() >= deadline) { if (current.starting) startEnded(refusal(status)); return; }
    }
    await new Promise(resolve => setTimeout(resolve, SIGN_IN_START_DELAYS[attempt] ?? SIGN_IN_START_SLOW));
    if (!current.starting) return;
  }
}

/* The computer controls send this while a restart, repair, or reset runs. The start controls
 * hold meanwhile, and the status is read again when the request ends. */
window.addEventListener(MAINTENANCE_EVENT, event => {
  const mode = (event as CustomEvent<{mode: RecoveryMode | null}>).detail?.mode ?? null;
  change({maintenance: mode});
  if (!mode) checkComputer();
});

/* The desktop controls send this on each change. The stream names no change of the computer itself, so read
 * the status when a desktop connects, which can start the computer, and when its session ends. A read that
 * already runs can hold the state from before, so a new read follows it. */
let desktopPhase = '';
window.addEventListener('platform-desktop-state', event => {
  const phase = (event as CustomEvent<{phase: string}>).detail.phase;
  if (phase === desktopPhase) return;
  desktopPhase = phase;
  if (phase !== 'ready' && phase !== 'ended' && phase !== 'off') return;
  if (inflight) void inflight.catch(() => undefined).then(checkComputer); else checkComputer();
});
