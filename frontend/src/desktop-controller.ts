/* The desktop session controller (ADR 0084 standalone entry).
 *
 * A faithful port of the desktop half of tenancy/static/tenancy/home.js: the
 * dated comments are that file's history and each rule is kept as it was. The
 * page's elements are injected, so the template page and the standalone
 * application drive the same controller. It holds no desktop authority: the
 * gateway admits, renews and fences every session. */
import {pageCsrf, retry, singleFlight, type ClientError} from './client';
import {mountDesktopControls, type DesktopControlsState} from './desktop';
import {createDesktopClipboard} from './desktop/clipboard';
import {attachDesktopTransport, displayExpiry, sendDesktopShortcut} from './desktop/transport';
import {
  createLegacyControls,
  desktopPost,
  type DesktopAuthorization,
  type DesktopControlsActions,
  type DesktopControlsHandle,
  type DesktopPage,
  type DesktopSessionContext,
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
  ctx.updateControls({canHide: false, shortcuts: false});
  ctx.desktopOpening = false;
  ctx.ticketIssued = false;
  ctx.pending = 0;
}

async function stopDesktopSession(
  ctx: DesktopSessionContext,
  notify = true,
  reason = 'Session ended',
  bestEffort = false,
) {
  if (ctx.closing) return;
  ctx.closing = true; ctx.updateControls({canOpen: false});
  const attempt = ++ctx.epoch, token = ctx.boundCsrf, retired = ctx.socket, wasWatching = ctx.watching;
  ctx.boundCsrf = null; ctx.socket = null; ctx.watching = false; ctx.sharedRun = null;
  retired?.close();
  clearDesktopDisplay(ctx);
  ctx.announce(wasWatching ? 'Watch ended' : 'Releasing', 'releasing');
  try {
    if (notify && token && !wasWatching) {
      if (bestEffort) {
        // Page teardown cannot confirm receipt or retirement. The
        // server's existing expiry/fencing remains authoritative.
        if (typeof token === 'string' && token.length <= 256)
          desktopPost('/desktop/api/release', token, true).catch(() => {});
        if (ctx.epoch === attempt) ctx.announce('Release not confirmed');
        return;
      }
      await desktopPost('/desktop/api/release', token);
    }
    if (ctx.epoch === attempt) ctx.announce(reason, ['Computer released', 'Watch ended', 'Computer off'].includes(reason) ? 'off' : 'ended');
  } catch (_) {
    if (ctx.epoch === attempt) {
      ctx.announce('Release not confirmed');
      ctx.failure('We couldn’t confirm the computer was handed back. It is released automatically within a few minutes.');
    }
  } finally {
    if (ctx.epoch === attempt) { ctx.updateControls({canOpen: ctx.page.available}); ctx.closing = false; }
  }
}

async function openDesktopSession(ctx: DesktopSessionContext, afterBot = false) {
  if (!ctx.desktopState.canOpen || ctx.closing) return;
  if (ctx.watching) { ctx.autoWatch = false; await ctx.stop(false, 'Watch ended'); } // the desktop replaces the bot's screen
  const attempt = ++ctx.epoch;
  ctx.desktopOpening = true;
  ctx.ticketIssued = false;
  ctx.updateControls({canOpen: false, botAvailable: false, canTake: false, canUse: false});
  ctx.clearFailure();
  const startedAt = performance.now();
  let progressTimer: ReturnType<typeof setTimeout> | null = null;
  function showStartupProgress() {
    if (ctx.epoch !== attempt || ctx.closing) return;
    const seconds = Math.floor((performance.now() - startedAt) / 1000);
    ctx.announce(seconds ? `Starting desktop… ${seconds}s elapsed` : 'Starting desktop…', 'starting');
    progressTimer = setTimeout(showStartupProgress, 1000);
  }
  showStartupProgress();
  ctx.note('Starting or reopening the desktop can take about a minute. This page will connect automatically.');
  try {
    const authorization = await ctx.authorize();
    if (ctx.epoch !== attempt) return;
    ctx.boundCsrf = authorization.csrf;
    // A retiring generation can need 30 seconds plus clock margin,
    // publication, and boot before the host can admit its successor.
    const admissionDeadline = performance.now() + (authorization.eligibility_pending || afterBot ? 60000 : 0);
    const ticket = await retry(() => desktopPost<DesktopTicket>('/desktop/api/ticket', ctx.boundCsrf!, false, {takeover: true}), {
      active: () => ctx.epoch === attempt && !ctx.closing && !ctx.pageHiding
        && (!(authorization.eligibility_pending || afterBot) || performance.now() < admissionDeadline),
      delay: error => (authorization.eligibility_pending || afterBot) && [403, 503].includes(error.status!)
        && performance.now() < admissionDeadline ? Math.min(250, admissionDeadline - performance.now()) : null,
    });
    if (ctx.epoch !== attempt) {
      // Canceled while the ticket call was in flight: release any lease the server just issued,
      // unless a newer session has taken over or pagehide already sent a release.
      if (!ctx.pageHiding && !ctx.desktopOpening && !ctx.socket && !ctx.ticketIssued
          && typeof authorization.csrf === 'string' && authorization.csrf.length <= 256)
        desktopPost('/desktop/api/release', authorization.csrf, true).catch(() => {});
      return;
    }
    ctx.ticketIssued = true;
    displayExpiry(ctx, attempt, ticket.expires_in);
    if (ctx.epoch !== attempt) return;
    ctx.page.frame.src = '/desktop/frame/';
    ctx.page.frame.hidden = false; ctx.page.placeholder.hidden = true;
    ctx.announce('Connecting display…', 'connecting');
  } catch (exc) {
    const error = exc as ClientError;
    if (ctx.epoch === attempt) {
      ctx.desktopOpening = false;
      ctx.boundCsrf = null;
      ctx.updateControls({
        error: error.message,
        status: error.status === 401 ? 'Signed out' : error.status === 409 ? 'Computer busy' : 'Unavailable',
        note: '',
        phase: error.status === 401 ? 'unavailable' : error.status === 409 ? 'busy' : 'failed',
        canOpen: error.status !== 401 && ctx.page.available,
      });
      if (error.status === 401 && typeof window.dispatchEvent === 'function')
        window.dispatchEvent(new Event('platform-signed-out'));
    }
  } finally {
    if (progressTimer) clearTimeout(progressTimer);
  }
}

export function startDesktop(page: DesktopPage) {
  let watchController: WatchController | null = null;
  let controls: DesktopControlsHandle;

  const initialState: DesktopControlsState = {
    caption: page.initialCaption, status: page.initialStatus, note: page.initialNote, error: '',
    phase: page.available ? 'off' : 'unavailable', canOpen: page.available, canWatch: false,
    canHide: false, botAvailable: false, canTake: false, canUse: false, shortcuts: false,
  } as DesktopControlsState;

  const ctx: DesktopSessionContext = {
    page,
    desktopState: initialState,
    socket: null,
    channel: null,
    closing: false,
    pending: 0,
    boundCsrf: null,
    epoch: 0,
    watching: false,
    watchCsrf: null,
    watchTimer: null,
    autoWatch: true,
    watchedGeneration: null,
    browserUsed: false,
    activeRun: null,
    watchedMode: null,
    taking: false,
    desktopOpening: false,
    ticketIssued: false,
    runAgent: null,
    runAgentFor: null,
    armedRun: null,
    armedUntil: 0,
    sharedRun: null,
    statusTimer: null,
    expiryTimer: null,
    pageHiding: false,
    watchParked: false,
    watchState: '',
    clipboard: null!,
    authorize: singleFlight(() => retry(
      () => desktopPost<DesktopAuthorization>('/desktop/authorize', pageCsrf() || page.csrf),
      {
        active: () => !ctx.pageHiding,
        delay: (error, attempts) => error.status === 429 && attempts < 5 ? 1000 : null,
      },
    )),
    updateControls(changes) {
      ctx.desktopState = {...ctx.desktopState, ...changes};
      controls.update(changes);
      // Files starts the computer through this controller and shows its outcome (owner, 2026-10-19).
      if ('error' in changes || 'phase' in changes)
        window.dispatchEvent(new CustomEvent('platform-desktop-state', {detail: {phase: ctx.desktopState.phase, error: ctx.desktopState.error}}));
    },
    announce(message, phase) { ctx.updateControls({status: message, ...(phase ? {phase} : {})}); },
    failure(message) { ctx.updateControls({error: message, phase: 'failed'}); },
    note(message) { ctx.updateControls({note: message}); },
    clearFailure() { ctx.updateControls({error: ''}); },
    stop(notify = true, reason = 'Session ended', bestEffort = false) {
      return stopDesktopSession(ctx, notify, reason, bestEffort);
    },
    openDesktop(afterBot = false) {
      return openDesktopSession(ctx, afterBot);
    },
  };

  async function cancelOpening() {
    if (ctx.closing || !(ctx.desktopOpening || ctx.desktopState.phase === 'starting' || ctx.desktopState.phase === 'connecting')) return;
    const shouldRelease = ctx.ticketIssued;
    await ctx.stop(shouldRelease, 'Computer off');
    if (!ctx.closing && !ctx.desktopOpening && !ctx.socket) {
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
    take: () => (ctx.sharedRun ? watchController?.takeShared() : watchController?.takeControl()),
    use: () => watchController?.useComputer(),
    release: () => ctx.stop(true, 'Computer released'),
    shortcut: (name: string) => sendDesktopShortcut(ctx, name),
  };

  controls = page.controlsRoot
    ? mountDesktopControls(page.controlsRoot, ctx.desktopState, actions)
    : createLegacyControls(page, () => ctx.desktopState, next => { ctx.desktopState = next; }, actions);

  ctx.clipboard = createDesktopClipboard(page, {
    getChannel: () => ctx.channel,
    getEpoch: () => ctx.epoch,
    isWatching: () => ctx.watching,
    isClosing: () => ctx.closing,
    note: ctx.note,
  });

  window.addEventListener('platform-desktop-caption', event => {
    const detail = (event as CustomEvent).detail;
    if (typeof detail === 'string' && detail.length <= 256) ctx.updateControls({caption: detail});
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
