/* Initial session bootstrap: opening linked or remembered conversations with publication retry. */
import {sleep, type ClientError} from '../client';
import {isBotMissing, isStartupSuperseded} from './machine';
import {
  DEAD_BOT_NOTICE,
  linkedConversation,
  NO_LIVE_BOT,
  uuid,
  type ChatContext,
} from './types';

type StartupTarget = {
  id: string | null;
  acceptedLink: string | null;
  followedLink: boolean;
  notice: string;
};

async function prepareStartupTarget(ctx: ChatContext, botsRead: Promise<void>): Promise<StartupTarget> {
  const {state, storage} = ctx;
  let id = linkedConversation();
  const acceptedLink = id;
  // A conversation this tab opened itself is not a followed link, unless
  // it was one when the tab first opened it.
  const followedLink = uuid(id) && (storage.tabNote('followed') === id || storage.tabNote('opened') !== id);
  if (followedLink) storage.noteTab('followed', id!);
  if (uuid(id)) {
    try {
      const target = await ctx.transport.activeTarget(id);
      if (target !== id) id = target;
    } catch { /* Publication may still be settling; the normal retry path handles it. */ }
  }
  // A browser pointer is only a recovery fallback after the server confirms
  // the list is empty. A fresh conversation on every root visit
  // left the default bot with an empty remembered chat (2026-09-21).
  if (!uuid(id) && state.recent !== null) {
    await botsRead;
    if (!(state.scope && uuid(storage.recall('bot')) && !state.botsLoaded)) id = ctx.ops.openingContext();
  }
  return {id, acceptedLink, followedLink, notice: ''};
}

async function resolveStartupStep(
  ctx: ChatContext,
  targetState: StartupTarget,
  botsRead: Promise<void>,
  attempt: number,
): Promise<'done' | 'retry' | 'stop'> {
  const {state, storage, status, failure} = ctx;
  if (!uuid(targetState.id) && state.scope && uuid(storage.recall('bot')) && !state.botsLoaded) {
    await ctx.ops.refreshBots();
    if (isStartupSuperseded(state.machine) || state.machine.stopped || state.conversation) return 'stop';
    if (!state.botsLoaded) throw new Error('Agent choices are temporarily unavailable.');
  }
  // After a restart the authenticated list may answer 403 until the
  // member is published. Never race a successful create against that
  // unavailable list: it can strand this client in a blank chat while
  // another client opens the member's saved history.
  if (!uuid(targetState.id) && state.recent === null) {
    await ctx.ops.refreshConversations();
    if (state.machine.stopped || isStartupSuperseded(state.machine) || state.conversation) return 'stop';
    if (state.recent !== null) {
      await botsRead;
      if (state.machine.stopped || isStartupSuperseded(state.machine) || state.conversation) return 'stop';
      targetState.id = ctx.ops.openingContext();
    } else {
      if (attempt >= 120) {
        state.dispatch({type: 'STARTUP_UNAVAILABLE'});
        status('Unavailable');
        failure('Chat history did not become available. Reload this page to try again.');
        return 'stop';
      }
      state.dispatch({type: 'STARTUP_RETRYING'});
      status(attempt < 20 ? 'Connecting to your conversations…' : 'Still waiting for chat access…');
      if (attempt > 0 && attempt % 20 === 0) await ctx.transport.authorize();
      await sleep(1000);
      return 'retry';
    }
  }
  let target = targetState.id;
  let preferred = !uuid(target) ? ctx.ops.rememberedBot() : undefined;
  if (!uuid(target) && !preferred) {
    preferred = await ctx.ops.firstLoginBot();
    if (state.machine.stopped || isStartupSuperseded(state.machine) || state.conversation) return 'stop';
  }
  if (preferred) {
    // The general list is bounded; this bot's context may be outside it.
    target = await ctx.ops.refreshBotConversations(preferred.id);
    if (state.machine.stopped || isStartupSuperseded(state.machine) || state.conversation) return 'stop';
  }
  if (!uuid(target) && state.knownBots.length && state.knownBots.every(item => item.suspended)) {
    // Never start a conversation with a suspended bot.
    state.dispatch({type: 'STARTUP_UNAVAILABLE'});
    status('Unavailable');
    failure(NO_LIVE_BOT);
    return 'stop';
  }
  if (!uuid(target)) {
    target = await ctx.transport.request<string>('ensure', preferred ? {bot: preferred.id} : {});
    if (state.machine.stopped || isStartupSuperseded(state.machine) || state.conversation) return 'stop'; // a choice opened meanwhile
  }
  await ctx.ops.open(target!);
  // A reload keeps the address's conversation. When its bot has since
  // been deleted, unshared or left, opening it stranded the page on
  // "This bot is unavailable" (2026-10-11): open a live one instead.
  // A link the person followed still opens its history read-only,
  // on every reload of this tab too.
  if (isBotMissing(state.machine) && !isStartupSuperseded(state.machine) && state.conversation === target
      && !targetState.followedLink && await ctx.ops.openLive(target!)) {
    targetState.notice = DEAD_BOT_NOTICE;
  }
  if (targetState.notice && !state.machine.stopped) failure(targetState.notice);
  if (!state.botsLoaded || !state.knownBots.length) void ctx.ops.refreshBots();
  state.dispatch({type: 'STARTUP_READY'});
  return 'done';
}

export async function startChatSession(ctx: ChatContext): Promise<void> {
  const {state, storage, composer, status, failure} = ctx;
  composer.setAvailability({canCreate: false});
  state.dispatch({type: 'STARTUP_AUTHORIZING'});
  try {
    await ctx.transport.authorize();
    state.dispatch({type: 'STARTUP_LOADING'});
    // The rail does not wait for a conversation: a saved one still being
    // retried left it empty (2026-09-25).
    const botsRead = ctx.ops.refreshBots();
    // ADR 0106: a remembered bot still opens its current server context.
    // On a direct conversation deep link, don't block opening that conversation behind the full list read.
    const recentRead = ctx.ops.refreshConversations();
    if (!uuid(linkedConversation())) await recentRead;
    const targetState = await prepareStartupTarget(ctx, botsRead);
    // Enrollment is asynchronously published; retry only read/create,
    // never create a second user turn following an uncertain submit.
    for (let i = 0; !state.machine.stopped; i++) {
      // Eligibility may still be pending on the first tries; the bots
      // list is read once the conversation itself has opened.
      // A link followed while these tries run (the hash changed and
      // hashchange opened it) wins over creating: without this, the
      // create that finally succeeded replaced the saved conversation
      // with an empty new one (2 of 10 restarts, 2026-09-16).
      if (isStartupSuperseded(state.machine)) return;
      const linked = linkedConversation();
      if (uuid(linked) && linked !== targetState.acceptedLink) {
        targetState.acceptedLink = linked;
        try { targetState.id = await ctx.transport.activeTarget(linked); }
        catch { targetState.id = linked; }
      }
      if (!uuid(targetState.id) && state.conversation) return;
      if (i > 0 && i % 5 === 0 && !state.knownBots.length) void ctx.ops.refreshBots();
      try {
        const outcome = await resolveStartupStep(ctx, targetState, botsRead, i);
        if (outcome === 'done' || outcome === 'stop') return;
      } catch (exc) {
        const error = exc as ClientError;
        // A background refresh may have ended the login while this reply was pending.
        if (isStartupSuperseded(state.machine) || state.machine.stopped) return;
        if (uuid(targetState.id) && error.status === 404 && storage.missingLongEnough(targetState.id)) {
          // A saved link from before a restart names a conversation
          // this host never had. Say so, drop it, and start a new one
          // rather than leaving the page on a dead link. Not before a
          // minute: while the host is still publishing this login the
          // edge answers a read with the same not-found it gives a
          // foreign object, and a saved conversation looked lost on
          // a world that had it (the cited-answer runs, 2026-09-15).
          storage.forget('missing.' + targetState.id);
          const dead = targetState.id;
          if (state.recent) state.recent = state.recent.filter(item => item.conversation !== dead);
          targetState.id = ctx.ops.newestLive();
          // Said once the replacement has opened: opening clears the failure line.
          targetState.notice = targetState.id
            ? 'The saved conversation in this link is not available to this account; your latest conversation was opened.'
            : 'The saved conversation in this link is no longer available; a new conversation was started.';
          window.history.replaceState(null, '', location.pathname + location.search);
          continue;
        }
        if (i >= 120) {
          state.dispatch({type: 'STARTUP_UNAVAILABLE'});
          status('Unavailable');
          failure(!state.botsLoaded
            ? 'Agent choices did not become available. Reload this page to try again.'
            : 'Chat access did not become available. Reload this page to try again.');
          return;
        }
        state.dispatch({type: 'STARTUP_RETRYING'});
        status(error.status === 404 && uuid(targetState.id) ? 'Opening your saved conversation…'
          : i < 20 ? 'Connecting to your conversations…' : 'Still waiting for chat access…');
        if (i > 0 && i % 20 === 0) await ctx.transport.authorize();
        await sleep(1000);
      }
    }
  } catch (exc) {
    if (state.machine.stopped) return;
    state.dispatch({type: 'STARTUP_UNAVAILABLE'});
    failure((exc as Error).message);
    status('Unavailable');
  } finally {
    composer.setAvailability({canCreate: !state.machine.stopped && !!state.token});
  }
}
