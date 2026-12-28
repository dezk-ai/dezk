/* Chat edge authorization, authenticated RPC requests, idempotent turn admission, and warmup hints. */
import {authorizeChatToken, rejectSharedChatToken, setSharedChatToken} from '../chat-token';
import {post, retry, singleFlight, type ClientError} from '../client';
import {readWithTimeout} from '../read-timeout';
import {requestServiceProbe} from '../service-health';
import {
  currentBotId,
  isBotAvailable,
  isComputerOnDemand,
  isEpochActive,
} from './machine';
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
      // ADR 0071: authorizeChatToken sends the browser's zone with every shared call.
      const result = await authorizeChatToken(page.csrf, {
        onWait: () => status('Waiting for chat access…'),
      });
      if (!state.machine.stopped) {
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
    const activityRead = action === 'activity_state', token = state.token;
    try {
      return await (activityRead
        ? readWithTimeout(attempt => post<T>('/chat/api/' + action, token, {body, signal: attempt, onResponse}), signal)
        : post<T>('/chat/api/' + action, token, {body, signal, onResponse}));
    } catch (exc) {
      const error = exc as ClientError;
      if (activityRead && ['AbortError', 'TimeoutError'].includes(error.name)) throw error;
      if (error.signedOut) { ops.signedOut(); throw error; }
      if (error.status === 403 && refresh) {
        rejectSharedChatToken(token);
        // A late refusal of a token that is already replaced keeps the newer one.
        if (state.token === token) state.token = '';
        if (!state.token) {
          if (activityRead) await waitForActivityAuthorization(signal);
          else await authorize();
        }
        return request<T>(action, body, false, signal, onResponse);
      }
      throw Object.assign(new Error(chatFailure(error.status)), {status: error.status});
    }
  }

  async function submit(body: Pending, attempt: number): Promise<boolean> {
    // Only this idempotent admission is retried, with its original request key.
    // The host stores the turn before it answers, which can take seconds while the computer starts.
    // Leaving the conversation frees the composer, and the admission continues so the message is not parked.
    const left = new Promise<boolean>(resolve => {
      state.leaveSubmission = () => {
        state.dispatch({type: 'ADMISSION_LEFT'});
        resolve(false);
      };
    });
    state.dispatch({type: 'ADMISSION_START', request: body.request});
    try {
      const admitted = retry(() => request('submit', body), {
        active: () => !state.machine.stopped,
        // 503 is a lapse of the host's published freshness (a barrier, a
        // slow publisher cycle) and clears within a cycle or two: keep
        // asking for about twenty seconds before giving the person the
        // "Queue saved turn" button. 403 is re-authorized, briefly.
        delay: (error, attempts) => error.status === 503
          ? (attempts < 12 ? Math.min(150 * 2 ** attempts, 3000) : null)
          : attempts < 3 && error.status === 403 ? 150 * 2 ** attempts : null,
      }).then(() => {
        // The composer empties itself, but not after the member has left this conversation.
        if (storage.draft(body.conversation)?.text === body.text) storage.keepDraft(body.conversation, {text: '', spoken: false});
        return true;
      }).finally(() => state.dispatch({type: 'ADMISSION_FINISH', request: body.request}));
      admitted.catch(() => {}); // after the member has left, the turn's Send now reports this
      await Promise.race([admitted, left]);
      return isEpochActive(state.machine, attempt);
    } catch (error) {
      if (!isEpochActive(state.machine, attempt)) return false;
      throw error;
    }
  }

  function hint() {
    if (!state.token || !state.conversation || state.machine.stopped || roomOpen() || document.hidden) return;
    const now = performance.now();
    if (now - state.lastWarmup < 60_000) return;
    state.lastWarmup = now;
    // No draft or identity fields. This hint never delays Send or retries.
    void post('/chat/api/warmup', state.token).catch(() => {});
  }

  function warmup() {
    if (!state.token || !state.conversation || state.machine.stopped || roomOpen() || document.hidden || isComputerOnDemand(state.machine)) return;
    if (!currentBotId(state.machine) || !isBotAvailable(state.machine) || extensionAssistantOpen()) { hint(); return; }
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
