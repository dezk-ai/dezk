/* Desktop iframe MessageChannel, WebSocket transport, expiry timer, and status polling. */
import {desktopPost, LIMIT, REASONS, type DesktopSessionContext, type DesktopStatus} from './types';

export function displayExpiry(ctx: DesktopSessionContext, attempt: number, seconds: number) {
  if (ctx.expiryTimer) clearTimeout(ctx.expiryTimer);
  // Presentation only: host consumers still enforce authority independently.
  // expires_in is computed after server-side preparation. Subtracting
  // the whole request duration again can close a freshly booted desktop.
  const remaining = Number.isFinite(seconds) ? Math.min(30, Math.max(0, seconds)) * 1000 : 0;
  ctx.expiryTimer = setTimeout(() => {
    if (ctx.epoch === attempt && !ctx.closing) void ctx.stop(false, 'Session expired');
  }, Math.max(0, remaining));
}

export async function pollDesktopStatus(ctx: DesktopSessionContext, attempt: number) {
  if (ctx.epoch !== attempt || ctx.closing || !ctx.boundCsrf || !ctx.socket) return;
  try {
    const current = await desktopPost<DesktopStatus>('/desktop/api/status', ctx.boundCsrf);
    if (ctx.epoch !== attempt || ctx.closing) return;
    if (!['attached', 'ready'].includes(current.state)) {
      await ctx.stop(false, REASONS[current.state] || 'Session ended');
      return;
    }
    displayExpiry(ctx, attempt, current.expires_in);
    if (current.renewable) {
      if (current.idle_in <= 30) ctx.note(`Session ends after inactivity in ${Math.ceil(current.idle_in)} seconds. Use the desktop to continue.`);
      else if (current.expires_in <= 10) ctx.note(`Reconnecting. The session may end in ${Math.ceil(current.expires_in)} seconds.`);
      else ctx.note(`Session time remaining: ${Math.ceil(current.session_in / 60)} minutes.`);
    } else ctx.note(`This session ends in ${Math.ceil(current.expires_in)} seconds.`);
  } catch (_) {
    if (ctx.epoch !== attempt || ctx.closing) return;
    ctx.note('Couldn’t renew the session. It stays open until its current end time.');
  }
  if (ctx.epoch === attempt && !ctx.closing) ctx.statusTimer = setTimeout(() => void pollDesktopStatus(ctx, attempt), 2000);
}

export function sendDesktopShortcut(ctx: DesktopSessionContext, name: string) {
  if (!ctx.channel || ctx.closing || ctx.page.frame.hidden) return;
  ctx.page.frame.contentWindow!.focus();
  ctx.channel.postMessage({type: 'shortcut', name});
}

function handleSocketMessage(ctx: DesktopSessionContext, port: MessagePort, bytes: unknown) {
  if (!ctx.watching && typeof bytes === 'string' && bytes.length <= 160) {
    let value: {type?: unknown; held?: unknown; run?: unknown};
    try { value = JSON.parse(bytes); } catch { void ctx.stop(); return; }
    const run = value?.run;
    if (value?.type !== 'input-lock' || typeof value.held !== 'boolean'
        || !(run === undefined || typeof run === 'string' && /^[0-9a-f-]{36}$/.test(run))) {
      void ctx.stop();
      return;
    }
    ctx.sharedRun = value.held && run ? run : null;
    if (value.held) {
      ctx.announce('The agent is using the browser', 'ready');
      ctx.note('Your typing and clicks wait while the agent takes this step. Take control stops the agent.');
    } else {
      ctx.announce('You have control', 'ready');
      ctx.note('');
    }
    ctx.updateControls({canTake: !!ctx.sharedRun && !ctx.taking});
    return;
  }
  if (ctx.watching && typeof bytes === 'string' && bytes.length <= 128) {
    let value: {type?: unknown; x?: unknown; y?: unknown};
    try { value = JSON.parse(bytes); } catch { void ctx.stop(); return; }
    const known = Number.isInteger(value?.x) && Number.isInteger(value?.y)
      && (value.x as number) >= 0 && (value.x as number) < 1024
      && (value.y as number) >= 0 && (value.y as number) < 768;
    if (value?.type !== 'pointer-position' || Object.keys(value).length !== 3
        || !(known || value.x === null && value.y === null)) {
      void ctx.stop();
      return;
    }
    port.postMessage({type: 'pointer-position', x: value.x, y: value.y});
    return;
  }
  if (!(bytes instanceof ArrayBuffer) || bytes.byteLength > LIMIT || ctx.pending + bytes.byteLength > 2 * LIMIT) {
    void ctx.stop();
    return;
  }
  ctx.pending += bytes.byteLength;
  port.postMessage({type: 'display', bytes}, [bytes]);
}

function openDesktopSocket(ctx: DesktopSessionContext, port: MessagePort, current: () => boolean) {
  if (ctx.socket) return;
  const connection = new WebSocket(
    `wss://${location.host}${ctx.watching ? '/desktop/watch-ws' : '/desktop/ws'}`,
    ctx.watching ? ['binary.cursor-v1', 'binary'] : ['binary'],
  );
  ctx.socket = connection;
  const connected = () => current() && ctx.socket === connection;
  connection.binaryType = 'arraybuffer';
  connection.onopen = () => { if (connected()) port.postMessage({type: 'open'}); };
  connection.onmessage = event => { if (connected()) handleSocketMessage(ctx, port, event.data); };
  connection.onclose = event => {
    if (connected()) void ctx.stop(false, REASONS[event.reason] || (ctx.watching ? 'Watch ended' : 'Session ended'));
  };
  connection.onerror = () => {
    if (connected()) ctx.failure(ctx.watching
      ? 'The computer screen could not be reached. It may still be starting; try again in a moment.'
      : 'The desktop connection could not be maintained.');
  };
}

export function attachDesktopTransport(ctx: DesktopSessionContext) {
  const {frame} = ctx.page;
  window.addEventListener('message', event => {
    if (event.source !== frame.contentWindow || event.origin !== 'null' || event.data?.type !== 'desktop-frame-ready'
        || !ctx.boundCsrf || ctx.channel || ctx.closing || frame.hidden) return;
    const ports = new MessageChannel();
    const port = ports.port1, attempt = ctx.epoch;
    ctx.channel = port;
    const current = () => ctx.channel === port && ctx.epoch === attempt && !ctx.closing;
    frame.contentWindow!.postMessage({type: 'desktop-channel', view_only: ctx.watching}, '*', [ports.port2]);
    port.onmessage = msg => {
      if (!current()) return;
      const data = msg.data;
      if (data?.type === 'initialized') {
        openDesktopSocket(ctx, port, current);
      } else if (data?.type === 'input') {
        if (!(data.bytes instanceof ArrayBuffer) || data.bytes.byteLength > LIMIT
            || ctx.socket?.readyState !== WebSocket.OPEN || ctx.socket.bufferedAmount > LIMIT) {
          void ctx.stop();
          return;
        }
        ctx.socket.send(data.bytes);
      } else if (data?.type === 'ack') {
        if (!Number.isInteger(data.size) || data.size < 0 || data.size > ctx.pending) { void ctx.stop(); return; }
        ctx.pending -= data.size;
      } else if (data?.type === 'ready') {
        if (ctx.watching) {
          ctx.announce(ctx.watchedMode === 'interactive' ? 'Watching your computer' : 'Watching the agent', 'watching');
          ctx.updateControls({canHide: true});
          ctx.note(ctx.watchedMode === 'interactive'
            ? 'Watching only. Your other browser controls this computer. Use computer to take control here.'
            : 'Watching only. The agent controls this computer. You can hide the view without stopping its work.');
          return;
        }
        ctx.updateControls({shortcuts: true});
        ctx.desktopOpening = false;
        ctx.clipboard.show();
        ctx.page.expandScreen(true);
        ctx.announce('You have control', 'ready');
        ctx.note('Paste keys use the computer clipboard in applications (Ctrl+V or Cmd+V). In the terminal, Shift+Insert or Ctrl+Shift+V pastes its native selection, which can differ from the copied clipboard. Use the paste buttons to import text from your device. Use Copy from computer to copy text out.');
        void pollDesktopStatus(ctx, attempt);
      } else if (data?.type === 'clipboard' && !ctx.watching && typeof data.text === 'string' && data.text.length <= 65536) {
        ctx.clipboard.onGuestClipboard(data.text);
      } else if (data?.type === 'close') {
        void ctx.stop();
      }
    };
  });
}
