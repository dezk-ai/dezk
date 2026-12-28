/* Conversation SSE stream loop, window subscription multiplexing, and visible-turn reconciliation. */
import {clientVersion, sleep, type ClientError} from '../client';
import {noteAccount, noteAccountPush, noteChanged, noteFeed, notePush} from '../feed';
import {requestServiceProbe} from '../service-health';
import {
  isChoiceActive,
  isConversationEpochActive,
  isEpochActive,
  isFollowedActive,
  isStreamReconciling,
  isStreamResubscribing,
} from './machine';
import {
  linkedConversation,
  noteMove,
  outcomes,
  type ChatContext,
  type WindowSubscription,
} from './types';

async function isolateRefusedSubscription(
  ctx: ChatContext,
  attempt: number,
  subscribed: [string, WindowSubscription][],
): Promise<'stop' | 'removed' | 'none'> {
  const {state} = ctx;
  // The batch does not identify its refused subscription. Existing reads
  // isolate it without ending healthy siblings or opening extra streams.
  let removed = false;
  for (const [key, item] of subscribed) {
    try {
      await ctx.transport.request(
        key === 'activity' ? 'activity_state' : 'room_history',
        key === 'activity' ? {} : item.subscription,
      );
    } catch (exc) {
      if (!isEpochActive(state.machine, attempt)) return 'stop';
      const error = exc as ClientError;
      if (error.signedOut || ![400, 404].includes(error.status || 0)) throw error;
      if (state.windowSubscriptions.get(key) !== item) continue;
      state.windowSubscriptions.delete(key);
      removed = true;
      item.end(new Error('This pane is unavailable for your sign-in.'));
    }
    if (!isEpochActive(state.machine, attempt)) return 'stop';
  }
  return removed ? 'removed' : 'none';
}

async function handleStreamNotOk(ctx: ChatContext, attempt: number, responseStatus: number): Promise<'stop'> {
  const {state, storage, composer, status, failure} = ctx;
  // The host no longer serves this conversation to this sign-in:
  // a sign-in that has ended (suspension, sign-out elsewhere)
  // is told so now by re-authorizing, not on the next send.
  await ctx.transport.authorize();
  if (!isEpochActive(state.machine, attempt)) return 'stop';
  if (responseStatus === 404 && state.conversation) {
    const previous = state.conversation;
    const selected = state.machine.choice;
    const navigation = state.machine.followed;
    const target = await ctx.transport.activeTarget(previous).catch((exc: ClientError) => {
      if (exc.signedOut) throw exc;
      return previous;
    });
    if (!isEpochActive(state.machine, attempt)
        || !isChoiceActive(state.machine, selected)
        || !isFollowedActive(state.machine, navigation)) return 'stop';
    if (target !== previous) {
      // A reset elsewhere retires this context. Follow the same bot's
      // authorized current context, as a fresh linked visit does.
      state.dispatch({type: 'STARTUP_SUPERSEDE'});
      state.pending = null;
      composer.showDraft('');
      noteMove('stream-retired', previous, target);
      const current = () => isChoiceActive(state.machine, selected) && isFollowedActive(state.machine, navigation)
        && [previous, target].includes(linkedConversation() || '');
      const result = await ctx.ops.openWithRetry(target, current);
      if (result === 'missing') {
        failure('This conversation is no longer available. Choose another conversation or start a new one.');
      } else if (typeof result === 'object') {
        if (result.signedOut) ctx.ops.signedOut(); else failure(result.message);
      }
      return 'stop';
    }
  }
  if (responseStatus === 404 && state.conversation && storage.missingLongEnough(state.conversation)) {
    // The same grace as a saved link: a restarted host answers
    // not-found while it republishes this login.
    ctx.cache.deleteConversation(state.conversation);
    state.resumeToken = '';
    state.dispatch({type: 'STREAM_STOPPED', epoch: attempt});
    status('Unavailable');
    failure('This conversation is no longer available. Choose another conversation or start a new one.');
    return 'stop';
  }
  throw new Error('Unable to reopen the conversation.');
}

async function readStreamResponse(
  ctx: ChatContext,
  attempt: number,
  response: Response,
  windowed: boolean,
  onDelivered: () => void,
  onCurrent?: () => void,
): Promise<'stop' | 'done'> {
  const {state, status} = ctx;
  const reader = response.body!.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let received = false;

  while (isEpochActive(state.machine, attempt)) {
    const {done, value} = await reader.read();
    if (done) {
      // A stream the host closed without a byte is a sign-in it
      // stopped honouring; ask, so an idle tab learns it too.
      if (!received) await ctx.transport.authorize();
      break;
    }
    received = true;
    onDelivered();
    state.lastStreamByteAt = Date.now();
    noteFeed(state.lastStreamByteAt);
    buffer += decoder.decode(value, {stream: true});
    if (buffer.length > 2 * 1024 * 1024) throw new Error('Conversation is too large to display.');
    let end: number;
    let ended = false;
    while ((end = buffer.indexOf('\n\n')) >= 0) {
      const event = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      if (event === ': push' || event === ': poll') notePush(event === ': push' ? 'push' : 'poll');
      else if (event === ': current') onCurrent?.();
      else if (event === ': changed') noteChanged();
      else if (event === ': push account' || event === ': poll account') noteAccountPush(event === ': push account');
      else if (event.startsWith(': account ')) {
        const [topic, scope] = event.slice(10).split(' ');
        noteAccount(topic, scope);
      } else if (event.startsWith(': since ')) {
        const parts = event.slice(8).split(' ');
        if (windowed ? parts.length === 2 && parts[0] === 'conversation:' + state.conversation : parts.length === 1) {
          state.resumeToken = parts[parts.length - 1];
          if (state.conversation) ctx.cache.patchConversation(state.conversation, {resumeToken: state.resumeToken});
          onCurrent?.();
        }
      } else if (event.startsWith('data: ')) {
        if (!isEpochActive(state.machine, attempt)) return 'stop';
        let data = JSON.parse(event.slice(6));
        if (windowed) {
          if (data.key !== 'conversation:' + state.conversation) {
            const item = state.windowSubscriptions.get(data.key);
            if (item && data.ended) { state.windowSubscriptions.delete(data.key); item.end(); }
            else if (item) item.data(data.data);
            continue;
          }
          // The conversation's own subscription ended: reopen, as a closed page stream does.
          if (data.ended) { ended = true; break; }
          data = data.data;
        }
        const turns = await ctx.ops.acceptPage(data);
        if (!isEpochActive(state.machine, attempt)) return 'stop';
        ctx.ops.render(turns);
        status('Up to date');
        const signature = outcomes(turns);
        if (signature !== state.scheduleSignature) {
          state.scheduleSignature = signature;
          void ctx.ops.refreshSchedules(attempt);
        } else if (!(turns || []).some(turn => ['admitted', 'canceling'].includes(turn.state as string))) ctx.ops.followJobs(attempt);
      }
    }
    if (ended) { state.stream?.abort(); break; }
  }
  return 'done';
}

export function createStreamController(ctx: ChatContext) {
  const {state, storage, status, failure} = ctx;

  const resubscribe = () => {
    if (state.stream && !state.stream.signal.aborted) {
      state.dispatch({type: 'STREAM_RESUBSCRIBE'});
      state.stream.abort();
    }
  };

  async function watch(attempt: number, revalidateOnFail = false) {
    // Consecutive attempts that delivered nothing. A refused or failing
    // stream used to retry every 1.5 s forever, re-authorizing each time;
    // it now backs off to 30 s, and a sustained not-found ends it.
    let failures = 0;
    let needsFallbackRead = revalidateOnFail;
    let needsFollowConfirm = revalidateOnFail;
    const confirmAutoRead = () => {
      if (!needsFollowConfirm || !isEpochActive(state.machine, attempt) || !state.conversation) return;
      needsFollowConfirm = false;
      ctx.views.view.confirmTurns(state.conversation, state.lastTurns);
    };
    const fallbackRead = () => {
      if (!needsFallbackRead || !isEpochActive(state.machine, attempt)) return;
      needsFallbackRead = false;
      const owner = state.conversation;
      void ctx.ops.readHistory(owner).then(turns => {
        if (isConversationEpochActive(state.machine, attempt, state.conversation, owner) && turns) {
          needsFollowConfirm = false;
          ctx.ops.render(turns);
          const signature = outcomes(turns);
          if (signature !== state.scheduleSignature) {
            state.scheduleSignature = signature;
            void ctx.ops.refreshSchedules(attempt);
          }
        }
      }).catch(exc => {
        if ((exc as ClientError).status === 404 && owner) {
          ctx.cache.deleteConversation(owner);
          if (isConversationEpochActive(state.machine, attempt, state.conversation, owner) && storage.missingLongEnough(owner)) {
            state.resumeToken = '';
            status('Unavailable');
            failure('This conversation is no longer available. Choose another conversation or start a new one.');
          }
        }
      });
    };
    while (isEpochActive(state.machine, attempt)) {
      state.dispatch({type: 'STREAM_CONNECTING', epoch: attempt});
      state.stream = new AbortController();
      // ADR 0178: with a room or activity pane open, the window's one stream
      // carries them beside the conversation; without one, the page stream.
      const subscribed = [...state.windowSubscriptions.entries()];
      const windowed = subscribed.length > 0;
      let delivered = false;
      // An unchanged conversation gets no turns, so its first answer says that the page is up to date.
      let current = false;
      const onCurrent = () => {
        confirmAutoRead();
        if (current || !isEpochActive(state.machine, attempt)) return;
        current = true;
        status('Up to date');
      };
      try {
        const since = state.resumeToken ? {since: state.resumeToken} : {};
        const response = await fetch(windowed ? '/chat/api/window_stream' : '/chat/api/stream_page', {
          method: 'POST',
          credentials: 'same-origin',
          signal: state.stream.signal,
          headers: {'Content-Type': 'application/json', 'X-CSRFToken': state.token, 'X-Client-Version': clientVersion},
          body: JSON.stringify(
            windowed
              ? {subscriptions: [{conversation: state.conversation, limit: 50, ...since}, ...subscribed.map(([, item]) => item.subscription)]}
              : {conversation: state.conversation, limit: 50, ...since},
          ),
        });
        if (windowed && (response.status === 404 || response.status === 400)) {
          const outcome = await isolateRefusedSubscription(ctx, attempt, subscribed);
          if (outcome === 'stop') return;
          if (outcome === 'removed') {
            state.dispatch({type: 'STREAM_RESUBSCRIBE_CONSUMED', epoch: attempt});
            continue;
          }
          // No pane read explained the refusal: retain them and use the ordinary
          // conversation publication grace and reconnect backoff below.
        }
        if (response.status === 403) {
          await ctx.transport.authorize();
          await sleep(1000);
          continue;
        }
        if (response.status === 503) {
          fallbackRead();
          // The edge has no room for another stream right now: capacity,
          // not authority. Wait a while, longer each time, and try again
          // without asking the control plane to re-authorize.
          status('Waiting for a free connection…');
          await sleep(3000 + Math.random() * 4000);
          continue;
        }
        if (!response.ok) {
          await handleStreamNotOk(ctx, attempt, response.status);
          return;
        }
        if (state.conversation) storage.forget('missing.' + state.conversation);
        const outcome = await readStreamResponse(ctx, attempt, response, windowed, () => {
          delivered = true;
          needsFallbackRead = false;
          failures = 0;
          state.dispatch({type: 'STREAM_STREAMING', epoch: attempt});
        }, onCurrent);
        if (outcome === 'stop') return;
      } catch (exc) {
        if (isStreamResubscribing(state.machine)) {
          state.dispatch({type: 'STREAM_RESUBSCRIBE_CONSUMED', epoch: attempt});
          continue;
        }
        const error = exc as ClientError;
        if (error.signedOut) {
          state.dispatch({type: 'STREAM_STOPPED', epoch: attempt});
          status('Signed out');
          failure(error.message);
          return;
        }
        if (!isEpochActive(state.machine, attempt)) return;
        fallbackRead();
        // A proxy drops a long stream now and then, and a
        // reconnect with resumeToken is cheap; only a stream that fails again is news.
        if (!delivered || failures > 0) {
          if (error.name !== 'AbortError') requestServiceProbe();
          status('Connection interrupted. Reconnecting…');
        }
      }
      notePush('closed');
      failures = Math.min(failures + 1, 16);
      state.dispatch({type: 'STREAM_BACKOFF', epoch: attempt, failures});
      await sleep(failures <= 1 ? 1500 : Math.min(30_000, 1500 * 2 ** (failures - 1)) * (0.75 + Math.random() / 2));
    }
  }

  async function reconcileVisibleTurn(force = false) {
    if (state.machine.stopped || document.hidden || !state.conversation || isStreamReconciling(state.machine)
        || !state.lastTurns.some(turn => ['queued', 'admitted', 'canceling'].includes(turn.state as string))) return;
    const now = Date.now();
    if (!force && now - state.lastStreamByteAt < 12_000 && now - state.lastHistoryAt < 45_000) return;
    const owner = state.conversation;
    const attempt = state.machine.epoch;
    const stalled = !force && now - state.lastStreamByteAt >= 12_000;
    const willAbort = stalled && Boolean(state.stream && !state.stream.signal.aborted);
    state.dispatch({type: 'STREAM_RECONCILE_START', epoch: attempt, stalled: willAbort});
    // The 45-second history refresh does not mean the live stream stalled.
    // Replace only a stream that stopped sending bytes; its planned restart is silent.
    if (stalled) {
      state.lastStreamByteAt = now;
      if (willAbort) { state.stream!.abort(); }
    }
    try {
      const turns = await ctx.ops.readHistory(owner);
      if (isConversationEpochActive(state.machine, attempt, state.conversation, owner)) {
        ctx.ops.render(turns);
        status('Up to date');
      }
    } catch (exc) {
      if ((exc as ClientError).signedOut) ctx.ops.signedOut();
    } finally {
      state.dispatch({type: 'STREAM_RECONCILE_END', epoch: attempt});
    }
  }

  return {resubscribe, watch, reconcileVisibleTurn};
}
