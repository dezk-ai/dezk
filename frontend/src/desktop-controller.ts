/* The desktop session controller (ADR 0084 standalone entry).
 *
 * A faithful port of the desktop half of tenancy/static/tenancy/home.js: the
 * dated comments are that file's history and each rule is kept as it was. The
 * page's elements are injected, so the template page and the standalone
 * application drive the same controller. It holds no desktop authority: the
 * gateway admits, renews and fences every session. */
import {pageCsrf, retry, singleFlight, type ClientError} from './client';
import {mountDesktopControls} from './desktop';
import {createDesktopClipboard} from './desktop/clipboard';
import type {DesktopSessionContext} from './desktop/context';
import {
  createInitialDesktopMachine, currentBoundCsrf, currentEpoch, currentSharedRun, deriveDesktopControls,
  desktopReducer, isClosing, isOpening, isTicketIssued, isWatching,
} from './desktop/machine';
import {attachDesktopTransport, displayExpiry, sendDesktopShortcut} from './desktop/transport';
import {showToast} from './toast';
import {
  createLegacyControls,
  desktopPost,
  type DesktopAuthorization,
  type DesktopControlsActions,
  type DesktopControlsHandle,
  type DesktopPage,
  type DesktopTicket,
} from './desktop/types';
import {createWatchController, type WatchController} from './desktop/watch';

export type {DesktopPage} from './desktop/types';

function clearDesktopDisplay(ctx: DesktopSessionContext) {
  if (ctx.statusTimer) clearTimeout(ctx.statusTimer); ctx.statusTimer = null;
  if (ctx.expiryTimer) clearTimeout(ctx.expiryTimer); ctx.expiryTimer = null;
  const retired = ctx.channel;
  ctx.channel = null;
  retired?.postMessage({type: 'closed'});
  retired?.close();
  ctx.clipboard.reset();
  ctx.page.frame.hidden = true; ctx.page.frame.removeAttribute('src');
  ctx.page.placeholder.hidden = false;
  ctx.pending = 0;
}

async function stopDesktopSession(
  ctx: DesktopSessionContext,
  notify = true,
  reason = 'Session ended',
  bestEffort = false,
) {
  if (isClosing(ctx.machine)) return;
  const token = currentBoundCsrf(ctx.machine), retired = ctx.socket, wasWatching = isWatching(ctx.machine);
  ctx.socket = null;
  ctx.dispatch({type: 'RELEASE_START', status: wasWatching ? 'Watch ended' : 'Releasing'});
  const attempt = currentEpoch(ctx.machine);
  retired?.close();
  clearDesktopDisplay(ctx);
  try {
    if (notify && token && !wasWatching) {
      if (bestEffort) {
        // Page teardown cannot confirm receipt or retirement. The
        // server's existing expiry/fencing remains authoritative.
        if (typeof token === 'string' && token.length <= 256)
          desktopPost('/desktop/api/release', token, true).catch(() => {});
        ctx.dispatch({type: 'RELEASE_UNCONFIRMED', epoch: attempt, status: 'Release not confirmed'});
        return;
      }
      await desktopPost('/desktop/api/release', token);
    }
    ctx.dispatch({
      type: 'RELEASE_FINISHED',
      epoch: attempt,
      reason,
      outcome: ['Computer released', 'Watch ended', 'Computer off'].includes(reason) ? 'off' : 'ended',
    });
  } catch (_) {
    ctx.dispatch({
      type: 'RELEASE_UNCONFIRMED',
      epoch: attempt,
      status: 'Release not confirmed',
      error: 'We couldn’t confirm the computer was handed back. It is released automatically within a few minutes.',
    });
    if (currentEpoch(ctx.machine) === attempt) ctx.failure('We couldn’t confirm the computer was handed back. It is released automatically within a few minutes.');
  }
}

async function openDesktopSession(ctx: DesktopSessionContext, afterBot = false) {
  if (!ctx.desktopState.canOpen || isClosing(ctx.machine)) return;
  if (isWatching(ctx.machine)) {
    ctx.dispatch({type: 'WATCH_SET_AUTO', value: false});
    await ctx.stop(false, 'Watch ended'); // the desktop replaces the bot's screen
  }
  ctx.dispatch({type: 'OPEN_START'});
  const attempt = currentEpoch(ctx.machine);
  if (ctx.machine.session.phase !== 'starting') return;
  const startedAt = performance.now();
  let progressTimer: ReturnType<typeof setTimeout> | null = null;
  function showStartupProgress() {
    if (currentEpoch(ctx.machine) !== attempt || isClosing(ctx.machine)) return;
    const seconds = Math.floor((performance.now() - startedAt) / 1000);
    ctx.dispatch({type: 'OPEN_PROGRESS', status: seconds ? `Starting desktop… ${seconds}s elapsed` : 'Starting desktop…'});
    progressTimer = setTimeout(showStartupProgress, 1000);
  }
  showStartupProgress();
  ctx.note('Starting or reopening the desktop can take about a minute. This page will connect automatically.');
  try {
    const authorization = await ctx.authorize();
    if (currentEpoch(ctx.machine) !== attempt) return;
    ctx.dispatch({type: 'OPEN_AUTHORIZED', epoch: attempt, csrf: authorization.csrf});
    // A retiring generation can need 30 seconds plus clock margin,
    // publication, and boot before the host can admit its successor.
    const admissionDeadline = performance.now() + (authorization.eligibility_pending || afterBot ? 60000 : 0);
    const ticket = await retry(() => desktopPost<DesktopTicket>('/desktop/api/ticket', authorization.csrf, false, {takeover: true}), {
      active: () => currentEpoch(ctx.machine) === attempt && !isClosing(ctx.machine) && !ctx.pageHiding
        && (!(authorization.eligibility_pending || afterBot) || performance.now() < admissionDeadline),
      delay: error => (authorization.eligibility_pending || afterBot) && [403, 503].includes(error.status!)
        && performance.now() < admissionDeadline ? Math.min(250, admissionDeadline - performance.now()) : null,
    });
    if (currentEpoch(ctx.machine) !== attempt) {
      // Canceled while the ticket call was in flight: release any lease the server just issued,
      // unless a newer session has taken over or pagehide already sent a release.
      if (!ctx.pageHiding && !isOpening(ctx.machine) && !ctx.socket && !isTicketIssued(ctx.machine)
          && typeof authorization.csrf === 'string' && authorization.csrf.length <= 256)
        desktopPost('/desktop/api/release', authorization.csrf, true).catch(() => {});
      return;
    }
    ctx.dispatch({type: 'OPEN_TICKET_ISSUED', epoch: attempt});
    displayExpiry(ctx, attempt, ticket.expires_in);
    if (currentEpoch(ctx.machine) !== attempt) return;
    ctx.page.frame.src = '/desktop/frame/';
    ctx.page.frame.hidden = false; ctx.page.placeholder.hidden = true;
    ctx.dispatch({type: 'OPEN_DISPLAY_CONNECTING', epoch: attempt});
  } catch (exc) {
    const error = exc as ClientError;
    ctx.dispatch({
      type: 'OPEN_FAILED',
      epoch: attempt,
      error: error.message,
      status: error.status === 401 ? 'Signed out' : error.status === 409 ? 'Computer busy' : 'Unavailable',
      phase: error.status === 401 ? 'unavailable' : error.status === 409 ? 'busy' : 'failed',
    });
    if (currentEpoch(ctx.machine) === attempt && error.status !== 401 && error.status !== 409) {
      showToast(error.message, {tone: 'error', dedupeKey: 'desktop'});
    }
    if (currentEpoch(ctx.machine) === attempt && error.status === 401 && typeof window.dispatchEvent === 'function') {
      window.dispatchEvent(new Event('platform-signed-out'));
    }
  } finally {
    if (progressTimer) clearTimeout(progressTimer);
  }
}

export function startDesktop(page: DesktopPage) {
  let watchController: WatchController | null = null;
  let controls: DesktopControlsHandle;

  const initialMachine = createInitialDesktopMachine({
    available: page.available,
    caption: page.initialCaption,
    status: page.initialStatus,
    note: page.initialNote,
  });
  const initialState = deriveDesktopControls(initialMachine);

  const ctx: DesktopSessionContext = {
    page,
    machine: initialMachine,
    desktopState: initialState,
    socket: null,
    channel: null,
    pending: 0,
    watchTimer: null,
    statusTimer: null,
    expiryTimer: null,
    pageHiding: false,
    watchParked: false,
    clipboard: null!,
    authorize: singleFlight(() => retry(
      () => desktopPost<DesktopAuthorization>('/desktop/authorize', pageCsrf() || page.csrf),
      {
        active: () => !ctx.pageHiding,
        delay: (error, attempts) => error.status === 429 && attempts < 5 ? 1000 : null,
      },
    )),
    dispatch(event) {
      const prevControls = ctx.desktopState;
      const nextMachine = desktopReducer(ctx.machine, event);
      if (nextMachine === ctx.machine) return;
      ctx.machine = nextMachine;
      const nextControls = deriveDesktopControls(nextMachine);
      ctx.desktopState = nextControls;
      controls.update(nextControls);
      // Files starts the computer through this controller and shows its outcome (owner, 2026-10-19).
      if ((nextControls.error !== prevControls.error || nextControls.phase !== prevControls.phase)
          && typeof window.dispatchEvent === 'function') {
        window.dispatchEvent(new CustomEvent('platform-desktop-state', {detail: {phase: nextControls.phase, error: nextControls.error}}));
      }
    },
    announce(message, phase) { ctx.dispatch({type: 'ANNOUNCE', status: message, ...(phase ? {phase} : {})}); },
    failure(message) {
      ctx.dispatch({type: 'FAILURE', error: message});
      showToast(message, {tone: 'error', dedupeKey: 'desktop'});
    },
    note(message) { ctx.dispatch({type: 'NOTE', note: message}); },
    clearFailure() { ctx.dispatch({type: 'CLEAR_FAILURE'}); },
    stop(notify = true, reason = 'Session ended', bestEffort = false) {
      return stopDesktopSession(ctx, notify, reason, bestEffort);
    },
    openDesktop(afterBot = false) {
      return openDesktopSession(ctx, afterBot);
    },
  };

  async function cancelOpening() {
    const phase = ctx.machine.session.phase;
    if (isClosing(ctx.machine) || (phase !== 'starting' && phase !== 'connecting')) return;
    const shouldRelease = isTicketIssued(ctx.machine);
    await ctx.stop(shouldRelease, 'Computer off');
    if (!isClosing(ctx.machine) && !isOpening(ctx.machine) && !ctx.socket) {
      ctx.note('');
      ctx.clearFailure();
      if (ctx.watchTimer !== null) { clearTimeout(ctx.watchTimer); ctx.watchTimer = null; }
      void watchController?.pollWatch();
    }
  }

  const actions: DesktopControlsActions = {
    open: () => ctx.openDesktop(),
    cancel: () => cancelOpening(),
    watch: () => watchController?.startWatch(),
    hide: () => watchController?.hideWatch(),
    take: () => (currentSharedRun(ctx.machine) ? watchController?.takeShared() : watchController?.takeControl()),
    use: () => watchController?.useComputer(),
    release: () => ctx.stop(true, 'Computer released'),
    shortcut: (name: string) => sendDesktopShortcut(ctx, name),
  };

  controls = page.controlsRoot
    ? mountDesktopControls(page.controlsRoot, ctx.desktopState, actions)
    : createLegacyControls(page, () => ctx.desktopState, next => { ctx.desktopState = next; }, actions);

  ctx.clipboard = createDesktopClipboard(page, {
    getChannel: () => ctx.channel,
    getEpoch: () => currentEpoch(ctx.machine),
    isWatching: () => isWatching(ctx.machine),
    isClosing: () => isClosing(ctx.machine),
    note: ctx.note,
  });

  window.addEventListener('platform-desktop-caption', event => {
    const detail = (event as CustomEvent).detail;
    if (typeof detail === 'string' && detail.length <= 256) ctx.dispatch({type: 'CAPTION', caption: detail});
  });

  attachDesktopTransport(ctx);
  watchController = createWatchController(ctx);
  void watchController.pollWatch();

  window.addEventListener('pagehide', () => {
    if (ctx.pageHiding) return;
    ctx.pageHiding = true;
    return ctx.stop(true, 'Session ended', true);
  });
  // A bfcache return has no retained desktop authority; reconnect still
  // requires ordinary authorization and a fresh successful server ticket.
  window.addEventListener('pageshow', () => { ctx.pageHiding = false; });
}
