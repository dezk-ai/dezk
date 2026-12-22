/* Chat edge authorization, authenticated RPC requests, idempotent turn admission, and warmup hints. */
import {clearSharedChatToken, setSharedChatToken, sharedChatAuthorize} from '../chat-token';
import {pageCsrf, post, retry, singleFlight, type ClientError} from '../client';
import {readWithTimeout} from '../read-timeout';
import {requestServiceProbe} from '../service-health';
import {
  chatFailure,
  extensionAssistantOpen,
  roomOpen,
  uuid,
  type Active,
  type ChatContext,
  type ChatTransport,
  type Pending,
} from './types';

export function createChatTransport(ctx: ChatContext): ChatTransport {
  const {page, state, storage, status, computerStart, ops} = ctx;

  const authorize = singleFlight(async () => {
    try {
      // Publication can lag sign-in by a minute. The server still grants access.
      // ADR 0071: the browser's zone anchors the bot's clock and the person's schedules.
      let zone = '';
      try { zone = Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch { zone = ''; }
      const result = await sharedChatAuthorize(() => retry(
        () => post<{csrf: string; scope?: string}>('/chat/authorize', pageCsrf() || page.csrf, {
          authorization: true,
          body: zone ? {timezone: zone} : {},
        }),
        {
          active: () => !state.stopped,
          delay: (error, attempts) => {
            if (error.status === 429 && attempts < 10) {
              status('Waiting for chat access…');
              return 1000;
            }
            if ((error.status || 0) >= 500 && attempts < 20) {
              status('Waiting for chat access…');
              return 3000;
            }
            return null;
          },
        },
      ));
      if (!state.stopped) {
        state.token = result.csrf;
        setSharedChatToken(result.csrf);
        if (state.scope && typeof result.scope === 'string' && result.scope !== state.scope) ctx.cache.clear();
        storage.adoptScope(result.scope);
      }
    } catch (exc) {
      const error = exc as ClientError;
      if (error.signedOut) { ops.signedOut(); throw error; }
      throw new Error(error.status === 503 || error.status === 403
        ? 'Chat access is not available for this sign-in. Sign out and sign in again.'
        : 'Chat access could not be authorized.');
    }
  });

  async function waitForActivityAuthorization(signal?: AbortSignal) {
    try { await readWithTimeout(() => authorize(), signal); }
    catch (error) {
      // The shared flight has no caller signal; its fetch cannot report this wait's expiry.
      if ((error as Error).name === 'TimeoutError') requestServiceProbe();
      throw error;
    }
  }

  async function request<T = unknown>(
    action: string,
    body: unknown,
    refresh = true,
    signal?: AbortSignal,
    onResponse?: (response: Response) => void,
  ): Promise<T> {
    const activityRead = action === 'activity_state';
    try {
      return await (activityRead
        ? readWithTimeout(attempt => post<T>('/chat/api/' + action, state.token, {body, signal: attempt, onResponse}), signal)
        : post<T>('/chat/api/' + action, state.token, {body, signal, onResponse}));
    } catch (exc) {
      const error = exc as ClientError;
      if (activityRead && ['AbortError', 'TimeoutError'].includes(error.name)) throw error;
      if (error.signedOut) { ops.signedOut(); throw error; }
      if (error.status === 403 && refresh) {
        clearSharedChatToken();
        state.token = '';
        if (activityRead) await waitForActivityAuthorization(signal);
        else await authorize();
        return request<T>(action, body, false, signal, onResponse);
      }
      throw Object.assign(new Error(chatFailure(error.status)), {status: error.status});
    }
  }

  async function submit(body: Pending, attempt: number): Promise<boolean> {
    // Only this idempotent admission is retried, with its original request key.
    // The host stores the turn before it answers, which can take seconds while the computer starts.
    // Leaving the conversation frees the composer, and the admission continues so the message is not parked.
    const left = new Promise<boolean>(resolve => { state.leaveSubmission = () => resolve(false); });
    state.admitting.add(body.request);
    try {
      const admitted = retry(() => request('submit', body), {
        active: () => !state.stopped,
        // 503 is a lapse of the host's published freshness (a barrier, a
        // slow publisher cycle) and clears within a cycle or two: keep
        // asking for about twenty seconds before giving the person the
        // "Queue saved turn" button. 403 is re-authorized, briefly.
        delay: (error, attempts) => error.status === 503
          ? (attempts < 12 ? Math.min(150 * 2 ** attempts, 3000) : null)
          : attempts < 3 && error.status === 403 ? 150 * 2 ** attempts : null,
      }).then(() => true).finally(() => state.admitting.delete(body.request));
      admitted.catch(() => {}); // after the member has left, the turn's Send now reports this
      await Promise.race([admitted, left]);
      return !state.stopped && attempt === state.epoch;
    } catch (error) {
      if (state.stopped || attempt !== state.epoch) return false;
      throw error;
    }
  }

  function hint() {
    if (!state.token || !state.conversation || state.stopped || roomOpen() || document.hidden) return;
    const now = performance.now();
    if (now - state.lastWarmup < 60_000) return;
    state.lastWarmup = now;
    // No draft or identity fields. This hint never delays Send or retries.
    void post('/chat/api/warmup', state.token).catch(() => {});
  }

  function warmup() {
    if (!state.token || !state.conversation || state.stopped || roomOpen() || document.hidden || state.computerOnDemand) return;
    if (!state.currentBot || !state.conversationBotAvailable || extensionAssistantOpen()) { hint(); return; }
    const owner = state.conversation;
    void computerStart.typed().then(result => {
      if (result === 'unavailable' && owner === state.conversation) hint();
    });
  }

  async function activeContexts(): Promise<Active[]> {
    const rows = await request('active', {});
    if (!Array.isArray(rows)) throw new Error('Current chats are unavailable.');
    return (rows as Active[]).filter(
      row => row && (row.bot === null || uuid(row.bot)) && uuid(row.conversation),
    );
  }

  async function activeTarget(id: string): Promise<string> {
    const [context, contexts] = await Promise.all([
      request<{bot: string | null}>('conversation_bot', {conversation: id}),
      activeContexts(),
    ]);
    const active = contexts.find(row => row.bot === context.bot);
    return active?.conversation || id;
  }

  return {
    authorize,
    waitForActivityAuthorization,
    request,
    submit,
    warmup,
    hint,
    activeContexts,
    activeTarget,
  };
}
