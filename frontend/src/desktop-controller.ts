/* The desktop session controller (ADR 0084 standalone entry).
 *
 * A faithful port of the desktop half of tenancy/static/tenancy/home.js: the
 * dated comments are that file's history and each rule is kept as it was. The
 * page's elements are injected, so the template page and the standalone
 * application drive the same controller. It holds no desktop authority: the
 * gateway admits, renews and fences every session. */
import {mountDesktopControls, type DesktopControlsState} from './desktop';
import {post as clientPost, retry, singleFlight, sleep, type ClientError} from './client';
import {subscribeTurnActive, turnRecentlyActive} from './turn-activity';
import {ACTIVITY_EVENT} from './status-pills';
import {agentOf, type AgentOf} from './agent-directory';

type Legacy = {
  connect?: HTMLButtonElement | null; status?: HTMLElement | null;
  error?: HTMLElement | null; note?: HTMLElement | null; shortcuts?: HTMLElement | null;
};

export type DesktopPage = {
  frame: HTMLIFrameElement;
  placeholder: HTMLElement;
  /** The React desktop controls' container; without it the legacy buttons are wired. */
  controlsRoot?: HTMLElement | null;
  legacy: Legacy;
  clipboard?: {controls: HTMLElement | null; copy: HTMLButtonElement | null; paste: HTMLButtonElement | null;
    terminal?: HTMLButtonElement | null; status?: HTMLElement | null};
  /** The legacy "watch the bot" control, when the page offers it. */
  watch?: HTMLElement | null;
  /** The Django CSRF token the desktop authorization call takes. */
  csrf: string;
  /** Whether the page's server state allows opening the desktop. */
  available: boolean;
  initialStatus: string;
  initialCaption: string;
  initialNote: string;
  /** Show the screen large, as the ready desktop does. */
  expandScreen: (on: boolean) => void;
  /** Caption text for the legacy controls. */
  caption?: (text: string) => void;
};

const LIMIT = 4 * 1024 * 1024;
const reasons: Record<string, string> = {'expired': 'Session expired', 'idle': 'Session ended after inactivity',
  'session-limit': 'Session time limit reached', 'revoked': 'Access revoked',
  'authority-unavailable': 'Access could not be renewed', 'renewal-uncertain': 'Connection could not be renewed'};

export function startDesktop(page: DesktopPage) {
  const {frame, placeholder, legacy, available} = page;
  const watch = page.watch || null;
  let desktopState: DesktopControlsState = {
    caption: page.initialCaption, status: page.initialStatus, note: page.initialNote, error: '',
    phase: available ? 'off' : 'unavailable', canOpen: available, canWatch: false,
    canHide: false, botAvailable: false, canTake: false, canUse: false, shortcuts: false,
  } as DesktopControlsState;
  const actions = {open: () => openDesktop(), watch: () => startWatch(),
    hide: () => hideWatch(), take: () => (sharedRun ? takeShared() : takeControl()), use: () => useComputer(),
    release: () => stop(true, 'Computer released'),
    shortcut: (name: string) => desktopShortcut(name)};
  const controls = page.controlsRoot
    ? mountDesktopControls(page.controlsRoot, desktopState, actions)
    : legacyControls();
  let socket: WebSocket | null = null, channel: MessagePort | null = null, closing = false, pending = 0;
  let boundCsrf: string | null = null, epoch = 0;
  // Watching is view-only for either a bot or another login's desktop.
  // The relay grants no desktop slot and drops every input event.
  let watching = false, watchCsrf: string | null = null, watchTimer: ReturnType<typeof setTimeout> | null = null;
  // The bot's screen opens by itself once a turn uses the bot's browser
  // (ADR 0110, 2026-10-12). Its computer stays on between questions (ADR 0041)
  // and keeps whatever earlier turns left on screen, so a plain chat turn that
  // wakes it does not show that leftover screen (GUI sweep). Stopping the
  // watch, or opening the desktop, turns that off until the next generation.
  let autoWatch = true, watchedGeneration: unknown = null, browserUsed = false;
  let activeRun: string | null = null, watchedMode: string | null = null, taking = false, desktopOpening = false;
  // The agent whose turn holds the computer, read once for each run, and a Take control that
  // waits for a second choice because it stops a different agent's turn.
  let runAgent: AgentOf | null = null, runAgentFor: string | null = null, armedRun: string | null = null, armedUntil = 0;
  const working = () => runAgent ? runAgent.name : 'The agent';
  // ADR 0110 (2026-11-14): the agent run whose browser step holds this view's input, from the gateway.
  let sharedRun: string | null = null;
  let statusTimer: ReturnType<typeof setTimeout> | null = null, expiryTimer: ReturnType<typeof setTimeout> | null = null;
  let pageHiding = false, watchParked = false, watchState = '';
  // The idle check backs off to 1, 2 and 4 minutes while the tab sits
  // untouched, like the chat's active-conversation check. Using the
  // tab asks again at once when the check had backed off.
  const IDLE_DELAYS = [15_000, 60_000, 120_000, 240_000];
  let idleStep = 0, lastInput = Date.now();
  const touched = () => {
    lastInput = Date.now();
    if (idleStep === 0) return;
    idleStep = 0;
    if (watchTimer !== null && !document.hidden && !pageHiding) { clearTimeout(watchTimer); watchTimer = null; void pollWatch(); }
  };
  window.addEventListener('keydown', touched, {passive: true});
  window.addEventListener('pointerdown', touched, {passive: true});
  window.addEventListener('focus', touched);
  // A turn starting asks for the bot's screen at once instead of after a slow idle wait.
  subscribeTurnActive(running => {
    if (running) browserUsed = false;
    if (running && watchTimer !== null && !document.hidden && !pageHiding) { clearTimeout(watchTimer); watchTimer = null; void pollWatch(); }
  });
  document.addEventListener(ACTIVITY_EVENT, event => {
    const detail = (event as CustomEvent).detail;
    if (browserUsed || !Array.isArray(detail) || !detail.includes('browser')) return;
    browserUsed = true;
    if (autoWatch && !watching && watchTimer !== null && !document.hidden && !pageHiding) { clearTimeout(watchTimer); watchTimer = null; void pollWatch(); }
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && watchParked && !pageHiding && watchTimer === null) {
      watchParked = false; void pollWatch();
    }
  });
  const clipboardControls = page.clipboard?.controls || null;
  const copyButton = page.clipboard?.copy || null;
  const pasteButton = page.clipboard?.paste || null;
  const terminalPasteButton = page.clipboard?.terminal || null;
  const clipboardStatus = page.clipboard?.status || null;
  let clipboardNoticeTimer: ReturnType<typeof setTimeout> | undefined;
  function clipboardNotice(message: string) {
    note(message);
    if (!clipboardStatus) return;
    clearTimeout(clipboardNoticeTimer);
    clipboardStatus.textContent = message;
    clipboardStatus.hidden = false;
    clipboardNoticeTimer = setTimeout(() => { clipboardStatus.hidden = true; clipboardStatus.textContent = ''; }, 7000);
  }
  let guestClipboard: string | null = null;
  function pasteText(value: string, mode: 'application' | 'terminal' = 'application') {
    if (!channel || watching || closing) return;
    // The computer takes the text as UTF-8, so the limit is 64 KiB of UTF-8 bytes, for any letters.
    if (value.length > 65536 || new TextEncoder().encode(value).length > 65536) {
      clipboardNotice('Paste supports up to 64 KiB of text.');
      return;
    }
    channel.postMessage({type: 'paste', text: value, mode});
    clipboardNotice(mode === 'terminal' ? 'Pasted text into the terminal.' : 'Pasted text into the computer.');
  }
  copyButton?.addEventListener('click', async () => {
    if (!channel || watching || guestClipboard === null || !navigator.clipboard?.writeText) return;
    try {
      await navigator.clipboard.writeText(guestClipboard);
      clipboardNotice('Copied text from the computer.');
    } catch (_) { clipboardNotice('Browser clipboard access was denied. Allow clipboard access and try again.'); }
  });
  async function pasteClipboard(mode: 'application' | 'terminal') {
    if (!channel || watching) return;
    if (!navigator.clipboard?.readText) {
      clipboardNotice('Device clipboard access is unavailable. Use a browser that supports clipboard access. Paste keys use the computer clipboard in applications and the native selection in the terminal.');
      return;
    }
    const port = channel, attempt = epoch;
    try {
      const value = await navigator.clipboard.readText();
      if (channel !== port || epoch !== attempt || watching || closing) return;
      pasteText(value, mode);
    } catch (_) { clipboardNotice('Browser clipboard access was denied. Allow clipboard access and try the paste button again. Paste keys use the computer clipboard in applications and the native selection in the terminal.'); }
  }
  pasteButton?.addEventListener('click', () => void pasteClipboard('application'));
  terminalPasteButton?.addEventListener('click', () => void pasteClipboard('terminal'));
  function legacyControls() {
    legacy.connect?.addEventListener('click', actions.open);
    for (const button of legacy.shortcuts?.querySelectorAll('button') || []) {
      button.addEventListener('mousedown', event => event.preventDefault());
      button.addEventListener('click', () => actions.shortcut((button as HTMLElement).dataset.desktopShortcut!));
    }
    return {update(changes: Partial<DesktopControlsState>) {
      desktopState = {...desktopState, ...changes};
      page.caption?.(desktopState.caption);
      if (legacy.status) legacy.status.textContent = desktopState.status;
      if (legacy.note) { legacy.note.textContent = desktopState.note; legacy.note.hidden = !desktopState.note; }
      if (legacy.error) { legacy.error.textContent = desktopState.error; legacy.error.hidden = !desktopState.error; }
      if (legacy.connect) legacy.connect.disabled = !desktopState.canOpen;
      if (legacy.shortcuts) legacy.shortcuts.hidden = !desktopState.shortcuts;
    }};
  }
  function updateControls(changes: Partial<DesktopControlsState>) {
    desktopState = {...desktopState, ...changes}; controls.update(changes);
    // Files starts the computer through this controller and shows its outcome (owner, 2026-10-19).
    if ('error' in changes || 'phase' in changes)
      window.dispatchEvent(new CustomEvent('platform-desktop-state', {detail: {phase: desktopState.phase, error: desktopState.error}}));
  }
  function announce(message: string, phase?: DesktopControlsState['phase']) { updateControls({status: message, ...(phase ? {phase} : {})}); }
  function failure(message: string) { updateControls({error: message, phase: 'failed'}); }
  function note(message: string) { updateControls({note: message}); }
  function clearFailure() { updateControls({error: ''}); }
  window.addEventListener('platform-desktop-caption', event => {
    const detail = (event as CustomEvent).detail;
    if (typeof detail === 'string' && detail.length <= 256) updateControls({caption: detail});
  });
  async function post<T = Record<string, unknown>>(url: string, token: string, keepalive = false, body: unknown = {}): Promise<T> {
    try { return await clientPost<T>(url, token, {body, keepalive, authorization: url === '/desktop/authorize'}); }
    catch (exc) {
      const error = exc as ClientError;
      error.message = error.status === 409 ? 'Your computer is still busy. Wait for the current desktop or agent turn to end, then try again.'
        : error.status === 401 ? 'Your sign-in has ended. Reload this page and sign in again.'
        : error.status === 403 ? 'Computer access was refused. Reload and sign in again, then try opening the desktop.'
        : error.status === 503 ? 'Your cloud computer could not be started or reached. Try again; if this continues, ask an administrator to check the computer.'
        : 'Desktop access is unavailable. Try again when your computer is ready.';
      throw error;
    }
  }
  type DesktopAuthorization = {csrf: string; eligibility_pending?: boolean};
  type DesktopStatus = {state: string; expires_in: number; renewable?: boolean; idle_in: number; session_in: number};
  type DesktopTicket = {expires_in: number};
  const authorize = singleFlight(() => post<DesktopAuthorization>('/desktop/authorize', page.csrf));

  function clearDisplay() {
    if (statusTimer) clearTimeout(statusTimer); statusTimer = null;
    if (expiryTimer) clearTimeout(expiryTimer); expiryTimer = null;
    const retired = channel;
    channel = null;
    retired?.postMessage({type: 'closed'});
    retired?.close();
    guestClipboard = null;
    clearTimeout(clipboardNoticeTimer);
    if (clipboardStatus) { clipboardStatus.hidden = true; clipboardStatus.textContent = ''; }
    if (copyButton) copyButton.disabled = true;
    if (clipboardControls) clipboardControls.hidden = true;
    frame.hidden = true; frame.removeAttribute('src');
    placeholder.hidden = false;
    updateControls({canHide: false, shortcuts: false});
    desktopOpening = false;
    pending = 0;
  }
  async function stop(notify = true, reason = 'Session ended', bestEffort = false) {
    if (closing) return;
    closing = true; updateControls({canOpen: false});
    const attempt = ++epoch, token = boundCsrf, retired = socket, wasWatching = watching;
    boundCsrf = null; socket = null; watching = false; sharedRun = null;
    retired?.close();
    clearDisplay();
    announce(wasWatching ? 'Watch ended' : 'Releasing', 'releasing');
    try {
      if (notify && token && !wasWatching) {
        if (bestEffort) {
          // Page teardown cannot confirm receipt or retirement. The
          // server's existing expiry/fencing remains authoritative.
          if (typeof token === 'string' && token.length <= 256)
            post('/desktop/api/release', token, true).catch(() => {});
          if (epoch === attempt) announce('Release not confirmed');
          return;
        }
        await post('/desktop/api/release', token);
      }
      if (epoch === attempt) announce(reason, ['Computer released', 'Watch ended'].includes(reason) ? 'off' : 'ended');
    } catch (_) {
      if (epoch === attempt) { announce('Release not confirmed'); failure('We couldn’t confirm the computer was handed back. It is released automatically within a few minutes.'); }
    } finally {
      if (epoch === attempt) { updateControls({canOpen: available}); closing = false; }
    }
  }
  function displayExpiry(attempt: number, seconds: number) {
    if (expiryTimer) clearTimeout(expiryTimer);
    // Presentation only: host consumers still enforce authority independently.
    // expires_in is computed after server-side preparation. Subtracting
    // the whole request duration again can close a freshly booted desktop.
    const remaining = Number.isFinite(seconds) ? Math.min(30, Math.max(0, seconds)) * 1000 : 0;
    expiryTimer = setTimeout(() => {
      if (epoch === attempt && !closing) stop(false, 'Session expired');
    }, Math.max(0, remaining));
  }
  async function pollStatus(attempt: number) {
    if (epoch !== attempt || closing || !boundCsrf || !socket) return;
    try {
      const current = await post<DesktopStatus>('/desktop/api/status', boundCsrf);
      if (epoch !== attempt || closing) return;
      if (!['attached', 'ready'].includes(current.state)) return stop(false, reasons[current.state] || 'Session ended');
      displayExpiry(attempt, current.expires_in);
      if (current.renewable) {
        if (current.idle_in <= 30) note(`Session ends after inactivity in ${Math.ceil(current.idle_in)} seconds. Use the desktop to continue.`);
        else if (current.expires_in <= 10) note(`Reconnecting. The session may end in ${Math.ceil(current.expires_in)} seconds.`);
        else note(`Session time remaining: ${Math.ceil(current.session_in / 60)} minutes.`);
      } else note(`This session ends in ${Math.ceil(current.expires_in)} seconds.`);
    } catch (_) {
      if (epoch !== attempt || closing) return;
      note('Couldn’t renew the session. It stays open until its current end time.');
    }
    if (epoch === attempt && !closing) statusTimer = setTimeout(() => pollStatus(attempt), 2000);
  }
  function desktopShortcut(name: string) {
    if (!channel || closing || frame.hidden) return;
    frame.contentWindow!.focus();
    channel.postMessage({type: 'shortcut', name});
  }
  function hideWatch() {
    if (!watching) return;
    autoWatch = false;
    return stop(false, 'Watch ended');
  }
  async function openDesktop(afterBot = false) {
    if (!desktopState.canOpen || closing) return;
    if (watching) { autoWatch = false; await stop(false, 'Watch ended'); }  // the desktop replaces the bot's screen
    const attempt = ++epoch;
    desktopOpening = true;
    updateControls({canOpen: false, botAvailable: false, canTake: false, canUse: false}); clearFailure();
    const startedAt = performance.now();
    let progressTimer: ReturnType<typeof setTimeout> | null = null;
    function showStartupProgress() {
      if (epoch !== attempt || closing) return;
      const seconds = Math.floor((performance.now() - startedAt) / 1000);
      announce(seconds ? `Starting desktop… ${seconds}s elapsed` : 'Starting desktop…', 'starting');
      progressTimer = setTimeout(showStartupProgress, 1000);
    }
    showStartupProgress();
    note('Starting or reopening the desktop can take about a minute. This page will connect automatically.');
    try {
      const authorization = await authorize();
      if (epoch !== attempt) return;
      boundCsrf = authorization.csrf;
      // A retiring generation can need 30 seconds plus clock margin,
      // publication, and boot before the host can admit its successor.
      const admissionDeadline = performance.now() + (authorization.eligibility_pending || afterBot ? 60000 : 0);
      const ticket = await retry(() => post<DesktopTicket>('/desktop/api/ticket', boundCsrf!, false, {takeover: true}), {
        active: () => epoch === attempt && !closing && !pageHiding
          && (!(authorization.eligibility_pending || afterBot) || performance.now() < admissionDeadline),
        delay: error => (authorization.eligibility_pending || afterBot) && [403, 503].includes(error.status!)
          && performance.now() < admissionDeadline ? Math.min(250, admissionDeadline - performance.now()) : null,
      });
      if (epoch !== attempt) return;
      displayExpiry(attempt, ticket.expires_in);
      if (epoch !== attempt) return;
      frame.src = '/desktop/frame/';
      frame.hidden = false; placeholder.hidden = true;
      announce('Connecting display…', 'connecting');
    } catch (exc) {
      const error = exc as ClientError;
      if (epoch === attempt) {
        desktopOpening = false;
        boundCsrf = null;
        updateControls({error: error.message, status: error.status === 401 ? 'Signed out' : error.status === 409 ? 'Computer busy' : 'Unavailable',
          note: '', phase: error.status === 401 ? 'unavailable' : error.status === 409 ? 'busy' : 'failed',
          canOpen: error.status !== 401 && available});
        if (error.status === 401 && typeof window.dispatchEvent === 'function')
          window.dispatchEvent(new Event('platform-signed-out'));
      }
    } finally {
      if (progressTimer) clearTimeout(progressTimer);
    }
  }
  window.addEventListener('message', event => {
    if (event.source !== frame.contentWindow || event.origin !== 'null' || event.data?.type !== 'desktop-frame-ready' || !boundCsrf || channel || closing || frame.hidden) return;
    const ports = new MessageChannel();
    const port = ports.port1, attempt = epoch;
    channel = port;
    const current = () => channel === port && epoch === attempt && !closing;
    frame.contentWindow!.postMessage({type: 'desktop-channel', view_only: watching}, '*', [ports.port2]);
    port.onmessage = event => {
      if (!current()) return;
      const data = event.data;
      if (data?.type === 'initialized') {
        if (socket) return;
        const connection = new WebSocket(`wss://${location.host}${watching ? '/desktop/watch-ws' : '/desktop/ws'}`, watching ? ['binary.cursor-v1', 'binary'] : ['binary']);
        socket = connection;
        const connected = () => current() && socket === connection;
        connection.binaryType = 'arraybuffer';
        connection.onopen = () => { if (connected()) port.postMessage({type: 'open'}); };
        connection.onmessage = event => {
          if (!connected()) return;
          const bytes = event.data;
          if (!watching && typeof bytes === 'string' && bytes.length <= 160) {
            let value;
            try { value = JSON.parse(bytes); } catch { return stop(); }
            const run = value?.run;
            if (value?.type !== 'input-lock' || typeof value.held !== 'boolean'
                || !(run === undefined || typeof run === 'string' && /^[0-9a-f-]{36}$/.test(run))) return stop();
            sharedRun = value.held && run ? run : null;
            if (value.held) {
              announce('The agent is using the browser', 'ready');
              note('Your typing and clicks wait while the agent takes this step. Take control stops the agent.');
            } else {
              announce('You have control', 'ready');
              note('');
            }
            updateControls({canTake: !!sharedRun && !taking});
            return;
          }
          if (watching && typeof bytes === 'string' && bytes.length <= 128) {
            let value;
            try { value = JSON.parse(bytes); } catch { return stop(); }
            const known = Number.isInteger(value?.x) && Number.isInteger(value?.y)
              && value.x >= 0 && value.x < 1024 && value.y >= 0 && value.y < 768;
            if (value?.type !== 'pointer-position' || Object.keys(value).length !== 3
                || !(known || value.x === null && value.y === null)) return stop();
            port.postMessage({type: 'pointer-position', x: value.x, y: value.y});
            return;
          }
          if (!(bytes instanceof ArrayBuffer) || bytes.byteLength > LIMIT || pending + bytes.byteLength > 2 * LIMIT) return stop();
          pending += bytes.byteLength;
          port.postMessage({type: 'display', bytes}, [bytes]);
        };
        connection.onclose = event => { if (connected()) stop(false, reasons[event.reason] || (watching ? 'Watch ended' : 'Session ended')); };
        connection.onerror = () => { if (connected()) failure(watching ? 'The computer screen could not be reached. It may still be starting; try again in a moment.' : 'The desktop connection could not be maintained.'); };
      } else if (data?.type === 'input') {
        if (!(data.bytes instanceof ArrayBuffer) || data.bytes.byteLength > LIMIT || socket?.readyState !== WebSocket.OPEN || socket.bufferedAmount > LIMIT) return stop();
        socket.send(data.bytes);
      } else if (data?.type === 'ack') {
        if (!Number.isInteger(data.size) || data.size < 0 || data.size > pending) return stop();
        pending -= data.size;
      } else if (data?.type === 'ready') {
        if (watching) {
          announce(watchedMode === 'interactive' ? 'Watching your computer' : 'Watching the agent', 'watching');
          updateControls({canHide: true});
          note(watchedMode === 'interactive'
            ? 'Watching only. Your other browser controls this computer. Use computer to take control here.'
            : 'Watching only. The agent controls this computer. You can hide the view without stopping its work.');
          return;
        }
        updateControls({shortcuts: true});
        desktopOpening = false;
        if (clipboardControls) clipboardControls.hidden = false;
        page.expandScreen(true);
        announce('You have control', 'ready');
        note('Paste keys use the computer clipboard in applications (Ctrl+V or Cmd+V). In the terminal, Shift+Insert or Ctrl+Shift+V pastes its native selection, which can differ from the copied clipboard. Use the paste buttons to import text from your device. Use Copy from computer to copy text out.');
        pollStatus(attempt);
      } else if (data?.type === 'clipboard' && !watching && typeof data.text === 'string' && data.text.length <= 65536) {
        guestClipboard = data.text;
        if (copyButton) copyButton.disabled = false;
      } else if (data?.type === 'close') stop();
    };
  });
  async function pollWatch() {
    watchTimer = null;
    if (document.hidden) {
      // A hidden tab asks nothing; it asks again as soon as it is shown.
      watchParked = true; return;
    }
    if (closing || desktopOpening || socket && !watching || !available) {
      if (watch) watch.hidden = true; return schedule();
    }
    try {
      if (!watchCsrf) watchCsrf = (await authorize()).csrf;
      const current = await post('/desktop/api/watch', watchCsrf!);
      watchState = typeof current.state === 'string' ? current.state : '';
      activeRun = typeof current.run === 'string' ? current.run : null;
      const turnConversation = activeRun && typeof current.conversation === 'string' ? current.conversation : null;
      const key = turnConversation ? `${activeRun} ${turnConversation}` : activeRun;
      if (key !== runAgentFor) {
        runAgentFor = key; runAgent = null;
        if (turnConversation) void agentOf(turnConversation).then(agent => {
          if (runAgentFor !== key) return;
          runAgent = agent;
          // The name shows now, not one poll later.
          if (agent && watchTimer !== null && !document.hidden && !pageHiding) { clearTimeout(watchTimer); watchTimer = null; void pollWatch(); }
        });
      }
      watchedMode = current.mode === 'interactive' || current.mode === 'automated' ? current.mode : null;
      if (current.generation !== null && current.generation !== watchedGeneration) {
        watchedGeneration = current.generation; autoWatch = true;  // a new bot computer: show it
      }
      if (current.state === 'available' && autoWatch && (browserUsed || watchedMode === 'interactive') && !watching) { startWatch(); return schedule(); }
      if (watch) watch.hidden = current.state !== 'available';
      const botAvailable = current.state !== 'idle';
      updateControls({botAvailable,
        canWatch: current.state === 'available' && !watching,
        canTake: botAvailable && !!activeRun && !taking,
        canUse: botAvailable && !activeRun && current.state !== 'starting' && !taking});
      if (watching && !taking && current.state !== 'idle') {
        announce(watchedMode === 'interactive' ? 'Your other browser controls the computer' :
          activeRun ? 'Agent is working; the screen may stay still' :
          'Agent has finished; you can use the computer', 'watching');
        // The note under the status follows it, so the two never disagree (GUI sweep).
        if (watchedMode !== 'interactive')
          note(activeRun ? `Watching only. ${working()} is working on this computer. Take control stops its turn; you can hide the view without stopping its work.`
            : 'Watching only. The agent has finished; choose Use computer to take over, or hide the view.');
      }
      if (current.state === 'available' && watchedMode !== 'interactive' && !watching && !socket && !closing && !taking && !desktopOpening) {
        // The status agrees with the note: a running computer never reads "Computer off" (screenshot review, 2026-10-13).
        announce('Computer on');
        note(activeRun && runAgent && !runAgent.current()
          ? `${runAgent.name} is working on this computer. Take control stops its turn.`
          : 'The computer is on. Its screen opens here when the agent uses its browser.');
      }
      if (current.state === 'idle' && !socket && !closing) {
        announce('No desktop connected here', 'off');
        note('');
      }
    } catch (_) {
      watchCsrf = null; if (watch) watch.hidden = true;
      updateControls({canWatch: false, canTake: false, canUse: false});
    }
    schedule();
    // Every 3 s while the screen matters (a turn runs, the screen is shown or starting) (GUI sweep),
    // else every 15 s, backing off while the tab is untouched.
    function schedule() {
      if (pageHiding) return;
      const quick = watching || !!activeRun || taking || desktopOpening || watchState === 'starting' || turnRecentlyActive();
      if (quick) { idleStep = 0; watchTimer = setTimeout(pollWatch, 3000); return; }
      watchTimer = setTimeout(pollWatch, IDLE_DELAYS[idleStep]);
      if (Date.now() - lastInput > 60_000) idleStep = Math.min(idleStep + 1, IDLE_DELAYS.length - 1);
    }
  }
  function startWatch() {
    if (closing || socket || watching || !watchCsrf) return;
    const attempt = ++epoch;
    watching = true; boundCsrf = watchCsrf; clearFailure(); if (watch) watch.hidden = true;
    updateControls({canWatch: false, canOpen: false});
    announce('Connecting to your computer screen…', 'connecting');
    // GUI sweep: the screen keeps whatever earlier turns left open; say so.
    note('Watching only. This is the agent’s computer as it is now, including windows earlier turns left open. Nothing you press reaches it until you take control.');
    frame.src = '/desktop/frame/';
    frame.hidden = false; placeholder.hidden = true;
    if (epoch !== attempt) return;
  }
  async function useComputer() {
    if (activeRun) return takeControl();
    autoWatch = false;
    if (watching) await stop(false, 'Watch ended');
    if (!closing) await openDesktop(true);
  }
  async function takeShared() {
    // The gateway names the run; Take control cancels it and the server returns this view's input.
    if (!sharedRun || taking || closing) return;
    const run = sharedRun;
    taking = true;
    updateControls({canTake: false});
    announce('Taking control…');
    try {
      const token = watchCsrf || (watchCsrf = (await authorize()).csrf);
      const result = await clientPost<{state: string}>('/desktop/api/take-control', token, {body: {run}});
      if (result.state === 'absent') note('That agent turn changed. Check the current computer status and try again.');
    } catch (_) {
      note('Take control could not be confirmed. The agent may still have control; try again.');
    } finally {
      taking = false;
      if (sharedRun === run) updateControls({canTake: true});
    }
  }
  function confirmed(run: string) {
    // Take control under one agent silently stopped another agent's turn. That needs a second choice.
    if (!runAgent || runAgent.current() || !runAgentFor?.startsWith(run)) return true;
    if (armedRun === run && Date.now() < armedUntil) { armedRun = null; return true; }
    armedRun = run; armedUntil = Date.now() + 15_000;
    note(`Take control stops the turn of ${runAgent.name}, a different agent. Choose Take control again within 15 seconds to stop it.`);
    return false;
  }
  async function takeControl() {
    if (!activeRun || taking || closing || !watchCsrf) return;
    if (!confirmed(activeRun)) return;
    const run = activeRun, token = watchCsrf;
    taking = true;
    updateControls({canTake: false, canUse: false});
    announce('Taking control…');
    note('Waiting for the agent and its computer access to stop safely.');
    try {
      while (!pageHiding) {
        const result = await clientPost<{state: string}>('/desktop/api/take-control', token,
                                                        {body: {run}});
        if (result.state === 'absent') {
          note('That agent turn changed. Check the current computer status and try again.');
          return;
        }
        if (result.state === 'ready') {
          autoWatch = false;
          if (watching) await stop(false, 'Watch ended');
          while (closing && !pageHiding) await sleep(50);
          if (!closing && !pageHiding) await openDesktop(true);
          return;
        }
        if (result.state !== 'pending') throw new Error('Invalid Take control status');
        await sleep(500);
      }
    } catch (_) {
      note('Take control could not be confirmed. The agent may still have control; try again.');
    } finally {
      taking = false;
      if (activeRun === run && !desktopOpening)
        updateControls({canTake: desktopState.botAvailable});
    }
  }
  watch?.addEventListener('click', startWatch);
  pollWatch();
  window.addEventListener('pagehide', () => {
    if (pageHiding) return;
    pageHiding = true;
    return stop(true, 'Session ended', true);
  });
  // A bfcache return has no retained desktop authority; reconnect still
  // requires ordinary authorization and a fresh successful server ticket.
  window.addEventListener('pageshow', () => { pageHiding = false; });
}
