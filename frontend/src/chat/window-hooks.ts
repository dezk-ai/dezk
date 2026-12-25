/* Window runtime hooks and page reader registration for streams, files, speech, and assistant relay. */
import {rejectSharedChatToken} from '../chat-token';
import {clientVersion, pageCsrf, retry, type ClientError} from '../client';
import {setPageReader} from '../page-reader';
import {slotText} from '../slots';
import {OPEN_READS, pageReads, type ChatContext} from './types';

async function readStreamedBytes(
  body: ReadableStream<Uint8Array>,
  contentLength: string | null,
  progress: (received: number, total: number | null) => void,
): Promise<ArrayBuffer> {
  const reader = body.getReader();
  const chunks: Uint8Array[] = [];
  const length = Number(contentLength);
  const total = Number.isSafeInteger(length) && length > 0 ? length : null;
  let received = 0;
  let lastProgress = 0;
  try {
    for (;;) {
      const part = await reader.read();
      if (part.done) break;
      chunks.push(part.value);
      received += part.value.byteLength;
      if (performance.now() - lastProgress >= 1000) {
        progress(received, total && received <= total ? total : null);
        lastProgress = performance.now();
      }
    }
    progress(received, total && received <= total ? total : null);
  } finally {
    reader.releaseLock();
  }
  const bytes = new Uint8Array(received);
  let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
  return bytes.buffer;
}

function installStreamHooks(ctx: ChatContext): void {
  const {page, state} = ctx;

  // ADR 0178: a pane follows a room or the activity view in the window's one stream.
  // The promise ends when the subscription ends; an aborted signal removes it.
  window.platformWindowSubscribe = (
    key: string,
    subscription: object,
    onData: (value: unknown) => void,
    signal: AbortSignal,
  ) => new Promise<void>((resolve, reject) => {
    // A pane may open before the conversation does: the stream that opens with it carries the pane.
    if (state.machine.stopped) { reject(new Error('Chat access is unavailable.')); return; }
    if (signal.aborted) { resolve(); return; }
    state.windowSubscriptions.get(key)?.end();
    state.windowSubscriptions.set(key, {
      subscription,
      data: onData,
      end: error => error ? reject(error) : resolve(),
    });
    signal.addEventListener('abort', () => {
      if (state.windowSubscriptions.get(key)?.data !== onData) return;
      state.windowSubscriptions.delete(key);
      ctx.ops.resubscribe();
      resolve();
    }, {once: true});
    ctx.ops.resubscribe();
  });

  // ADR 0178: the company activity view's one stream; it ends after two minutes or on a lost standing.
  window.platformActivityStream = async (onData: (value: unknown) => void, signal: AbortSignal) => {
    if (state.machine.stopped) throw new Error('Chat access is unavailable.');
    if (!state.token) await ctx.transport.authorize();
    const open = () => fetch('/chat/api/activity_stream', {
      method: 'POST',
      credentials: 'same-origin',
      signal,
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': state.token, 'X-Client-Version': clientVersion},
      body: '{}',
    });
    let response = await open();
    // A refused token is renewed once.
    if (response.status === 403) { await ctx.transport.authorize(); response = await open(); }
    if (!response.ok || !response.body) throw Object.assign(new Error('Activity is unavailable.'), {status: response.status});
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    while (true) {
      const {done, value} = await reader.read();
      if (done) return;
      buffer += decoder.decode(value, {stream: true});
      let at: number;
      while ((at = buffer.indexOf('\n\n')) >= 0) {
        const event = buffer.slice(0, at);
        buffer = buffer.slice(at + 2);
        if (event.startsWith('data: ')) onData(JSON.parse(event.slice(6)));
      }
    }
  };

  // ADR 0209 phase 2: the run owner's page relays its assistant bots' answered calls through the chat
  // edge. Only while the shell offers the assistant bots, and only these three actions; the content
  // service checks the owner, the signature, and the state of each call. Application guards.
  if (page.assistantBots) {
    window.platformAssistantRelay = async (action: string, values: unknown) => {
      if (!['assistant_calls', 'assistant_result', 'assistant_unavailable'].includes(action) || state.machine.stopped) {
        throw new Error('Assistant relay is unavailable.');
      }
      if (!state.token) await ctx.transport.authorize();
      return ctx.transport.request<Record<string, unknown>>(action, values);
    };
  }
}

function installReadHooks(ctx: ChatContext): void {
  const {state} = ctx;

  setPageReader(async (action: string, values: unknown, signal?: AbortSignal) => {
    // docs/editions.md: an extension adds its own reads (`page.read`); the open edition has its own reads only.
    if (![...OPEN_READS, ...pageReads('actions')].includes(action) || state.machine.stopped) {
      throw new Error(slotText('page.read-refusal', 'This page read is unavailable.'));
    }
    const activityRead = action === 'activity_state';
    if (!state.token) {
      if (activityRead) await ctx.transport.waitForActivityAuthorization(signal);
      else await ctx.transport.authorize();
    }
    // Activity history owns a cancellable metadata read; other actions keep their effect semantics.
    if (activityRead) return ctx.transport.request(action, values, true, signal);
    if (!pageReads('retried').includes(action)) return ctx.transport.request(action, values);
    // Authorization acknowledges enrollment before the edge has its published
    // authority. Refresh once, then let publication catch up without repeatedly
    // reenrolling. This closed action list contains reads only.
    let refreshed = false;
    return retry(async () => {
      try { return await ctx.transport.request(action, values, !refreshed); }
      catch (error) {
        if ((error as ClientError).status === 403) refreshed = true;
        throw error;
      }
    }, {
      active: () => !state.machine.stopped,
      delay: (error, attempts) => !error.signedOut && [403, 503].includes(error.status || 0) && attempts < 11 ? 1000 : null,
    });
  });

  // ADR 0145: one shown or attached file, as opaque bytes and the host's type.
  window.platformFileRead = async (values: unknown, progress?: (received: number, total: number | null) => void) => {
    if (state.machine.stopped) throw new Error('Files are unavailable.');
    if (!state.token) await ctx.transport.authorize();
    const response = await fetch('/chat/files', {
      method: 'POST',
      credentials: 'same-origin',
      signal: AbortSignal.timeout(5 * 60_000),
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': state.token, 'X-Client-Version': clientVersion},
      body: JSON.stringify(values),
    });
    if (response.redirected || response.status === 401) {
      throw Object.assign(new Error('Your sign-in has expired. Sign in again to download.'), {signedOut: true});
    }
    if (!response.ok) {
      throw new Error(response.status === 404 ? 'This file is no longer available.'
        : response.status === 403 ? 'File access was refused. Reload this page or sign in again.'
          : 'The file could not be loaded. Check your connection and try again.');
    }
    const data = progress && response.body
      ? await readStreamedBytes(response.body, response.headers.get('Content-Length'), progress)
      : await response.arrayBuffer();
    return {
      data,
      type: response.headers.get('X-File-Type') || 'application/octet-stream',
      name: decodeURIComponent(response.headers.get('X-File-Name') || 'file'),
    };
  };

  // ADR 0305 slice 2: the company voice's audio of one part of a reply, read by the chat edge from this member's own
  // conversation. The edge answers the number of parts beside the audio, and a plain sentence when it refuses.
  window.platformSpeechRead = async (values, signal) => {
    if (state.machine.stopped) throw new Error('Listen is unavailable. Reload this page.');
    if (!state.token) await ctx.transport.authorize();
    const send = () => fetch('/chat/speech', {
      method: 'POST',
      credentials: 'same-origin',
      signal,
      headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': state.token,
        'X-Page-CSRFToken': pageCsrf(),
        'X-Client-Version': clientVersion,
      },
      body: JSON.stringify(values),
    });
    const sent = state.token;
    let response = await send();
    const contentType = response.headers.get('Content-Type') || '';
    if (response.status === 403 && response.headers.get('X-CSRF-Failure') !== '1'
        && !contentType.includes('application/json') && !state.machine.stopped && !signal?.aborted) {
      rejectSharedChatToken(sent);
      if (state.token === sent) state.token = '';
      if (!state.token) await ctx.transport.authorize();
      if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
      if (state.machine.stopped) throw new Error('Listen is unavailable. Reload this page.');
      response = await send();
    }
    if (response.ok) {
      return {
        audio: await response.blob(),
        parts: Number(response.headers.get('X-Speech-Parts')) || 1,
        final: response.headers.get('X-Speech-Final') === '1',
      };
    }
    const body = await response.json().catch(() => ({}));
    throw Object.assign(
      new Error(typeof body.error === 'string' ? body.error
        : response.status === 404 ? 'This reply cannot be read aloud now.'
          : 'The reply could not be read aloud. Try again.'),
      {status: response.status},
    );
  };
}

export function installWindowHooks(ctx: ChatContext): void {
  installStreamHooks(ctx);
  installReadHooks(ctx);
}
