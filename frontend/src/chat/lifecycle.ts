/* Conversation lifecycle: opening, resetting, sign-out cleanup, fallback opening, and window event recovery. */
import {clearSharedChatToken} from '../chat-token';
import type {ClientError} from '../client';
import {PageHistory} from '../history';
import {forgetRunningReplies, stopReading} from '../read-aloud';
import {setRecapFacts} from '../recap';
import {formatRoute, parseRoute} from '../route';
import {mergeEditDraft} from '../routine-ui';
import {RUN_STOP_EVENT} from '../run-strip';
import {PREFETCH_FRESH_MS} from './cache';
import {
  currentBotId,
  isBotAvailable,
  isBotMissing,
  isChoiceActive,
  isEpochActive,
  isFollowedActive,
} from './machine';
import {
  DEAD_BOT_NOTICE,
  linkedConversation,
  NO_LIVE_BOT,
  noteMove,
  OPEN_FAILED,
  outcomes,
  roomOpen,
  uuid,
  type ChatContext,
} from './types';

function clearChatOnSignOut(ctx: ChatContext): void {
  const {state, storage, composer} = ctx;
  state.dispatch({type: 'SHUTDOWN'});
  state.stream?.abort();
  clearSharedChatToken();
  ctx.cache.clear();
  state.pages = null;
  state.lastTurns = [];
  ctx.views.view.clear();
  composer.setConversation(null);
  composer.setDraft('');
  storage.dropDrafts();
  ctx.views.routinesView?.update('', null);
  ctx.views.skillsView?.update('', null);
  ctx.ops.renderRail();
  composer.setAvailability({disabled: true, canCreate: false, running: null, runningRun: null, waiting: false});
}

function signedOut(ctx: ChatContext): void {
  const {state, status, failure} = ctx;
  if (state.machine.stopped) return;
  clearChatOnSignOut(ctx);
  window.dispatchEvent(new Event('platform-signed-out'));
  status('Signed out');
  failure('Your sign-in has ended. Reload this page and sign in again.');
}

async function openConversation(ctx: ChatContext, id: string, adoptUnsaved = false): Promise<void> {
  const {page, state, storage, composer, computerStart} = ctx;
  const attempt = state.dispatch({type: 'CONVERSATION_OPEN_START'}).epoch;
  state.stream?.abort();
  state.leaveSubmission();
  // ADR 0305: a reply of the conversation the member leaves is not read on.
  if (state.conversation !== id) { stopReading(); forgetRunningReplies(); }
  // A file stays with the conversation it was attached in, also when the member moves to another agent.
  if (state.conversation && state.conversation !== id) composer.clearFiles();
  const cached = ctx.cache.getConversation(id);
  state.conversation = id;
  ctx.ops.arrive(id);
  const draft = storage.draft(id);
  composer.setConversation(id, adoptUnsaved);
  composer.showDraft(draft?.text || '', draft?.spoken);
  computerStart.reset();
  ctx.ops.showTitle();
  state.lastStreamByteAt = Date.now();
  state.lastHistoryAt = Date.now();
  page.history.dataset.conversation = id;
  if (cached) {
    // Stale-while-revalidate: paint cached history and metadata immediately while
    // revalidating history and bot availability in parallel below.
    state.pages = cached.pages;
    state.lastTurns = cached.turns;
    state.resumeToken = cached.resumeToken;
    if (cached.botMeta) {
      state.dispatch({
        type: 'BOT_AVAILABLE',
        botId: cached.botMeta.bot,
        computerOnDemand: cached.botMeta.computerOnDemand,
      });
      state.header = {name: cached.botMeta.name, caption: 'Cloud computer'};
      ctx.drawHeader();
      ctx.ops.renderRail();
      composer.setAvailability({disabled: false});
    } else {
      state.dispatch({type: 'BOT_LOADING', hintBotId: null});
      state.header = {name: null, caption: 'Cloud computer'};
      ctx.drawHeader();
      ctx.ops.renderRail();
      composer.setAvailability({disabled: true});
    }
    ctx.views.routinesView?.update(id, cached.schedules);
    if (cached.schedules) setRecapFacts(id, {routines: cached.schedules});
    ctx.ops.seedSkillsFromCache(id, cached.botMeta?.bot ?? null, cached.attachedSkills);
    ctx.ops.render(cached.turns, true);
    state.scheduleSignature = outcomes(cached.turns);
  } else {
    state.resumeToken = '';
    const recentBot = state.recent?.find(item => item.conversation === id)?.bot ?? null;
    const hintId = recentBot || state.selectedBot || null;
    const hintBot = hintId ? state.knownBots.find(item => item.id === hintId && !item.suspended) : undefined;
    state.dispatch({type: 'BOT_LOADING', hintBotId: hintBot ? hintBot.id : currentBotId(state.machine)});
    if (hintBot) {
      state.header = {name: hintBot.name, caption: 'Cloud computer'};
      ctx.drawHeader();
      ctx.ops.renderRail();
    }
    ctx.views.routinesView?.update(id, null);
    ctx.views.skillsView?.update(id, null);
    composer.setAvailability({disabled: true});
    ctx.views.view.loading();
    state.pages = new PageHistory(before => {
      if (state.machine.stopped || state.conversation !== id) throw new DOMException('Conversation changed.', 'AbortError');
      return ctx.transport.request('history_page', {conversation: id, before, limit: 50});
    });
    state.lastTurns = [];
  }
  // The jobs belong to the agent of the conversation that the member left; the next read shows this agent's.
  ctx.views.jobsView?.update(id, []);
  // The drawer and tab parts of the route stay (ADR 0084 standalone entry).
  state.routed = id;
  storage.noteTab('opened', id);
  // The timeline's moment belongs to the conversation it was set in (ADR 0178).
  const route = parseRoute(location.hash);
  location.hash = formatRoute({...route, conversation: id, at: route.conversation === id ? route.at : null});
  page.conversationLink(id);
  // Warm cache hit with a valid server resume token: cached turns, header, and composer are
  // already painted. Attach stream_page with `since` right away to revalidate in 0 bytes (or
  // stream only if changed) instead of redundantly re-fetching a full 50-turn history_page.
  if (cached && cached.resumeToken) {
    const botFetch = ctx.ops.fetchConversationBot(id);
    botFetch.catch(() => {});
    // The cached turns are painted, but the server still decides whether the conversation exists. A conversation
    // deleted elsewhere opens as an uncached one: its read refuses, so that the caller can recover (open the
    // agent's latest conversation or start a new one) as on a first visit.
    const lookup = await botFetch.then(() => 'found', exc => (exc as ClientError)?.status === 404 ? 'gone' : 'unknown');
    if (!isEpochActive(state.machine, attempt)) return;
    if (lookup === 'gone') {
      ctx.cache.deleteConversation(id);
      return openConversation(ctx, id);
    }
    // Only a found conversation ends its grace period; a refused lookup keeps it.
    if (lookup === 'found') storage.forget('missing.' + id);
    page.clearFailure();
    void ctx.ops.showBot(0, botFetch).then(() => {
      if (!isEpochActive(state.machine, attempt)) return;
      composer.setAvailability({disabled: !isBotAvailable(state.machine)});
    });
    const cacheAge = Date.now() - cached.updatedAt;
    if (!cached.schedules || cacheAge >= PREFETCH_FRESH_MS) void ctx.ops.refreshSchedules(attempt);
    else void ctx.ops.refreshJobs(attempt);
    const botId = cached.botMeta?.bot ?? null;
    const botOwned = !!botId && state.knownBots.some(item => item.id === botId && !item.shared);
    const botSkills = botOwned && botId ? ctx.cache.getBotSkills(botId) : undefined;
    const skillsFresh = cached.attachedSkills !== null && cacheAge < PREFETCH_FRESH_MS
      && (!botOwned || (!!botSkills && botSkills.selected !== null && botSkills.personal !== null
        && Date.now() - botSkills.updatedAt < PREFETCH_FRESH_MS));
    if (!skillsFresh) void ctx.ops.refreshSkills(attempt);
    void ctx.ops.watch(attempt, true);
    return;
  }
  // Fetch latest history and conversation bot metadata in parallel; apply bot
  // metadata after history succeeds so error and preview-attribution semantics stay intact.
  const botFetch = ctx.ops.fetchConversationBot(id);
  botFetch.catch(() => {});
  let turns;
  try { turns = await ctx.ops.readHistory(state.conversation); }
  catch (exc) {
    // A read superseded by a later open reports nothing: its failure
    // would land on the page after the conversation had opened.
    if (!isEpochActive(state.machine, attempt)) return;
    if ((exc as ClientError).status === 404) ctx.cache.deleteConversation(id);
    // Nothing is open: a later check for "something else opened" must not
    // mistake this unread conversation for one.
    state.conversation = null;
    composer.setConversation(null);
    state.dispatch({type: 'CONVERSATION_OPEN_FAILED'});
    state.pages = null;
    state.lastTurns = [];
    state.resumeToken = '';
    state.header = {name: null, caption: 'Cloud computer'};
    ctx.drawHeader();
    ctx.ops.renderRail();
    ctx.views.routinesView?.update(id, null);
    ctx.views.skillsView?.update(id, null);
    composer.setAvailability({disabled: true});
    ctx.views.view.clear();
    ctx.ops.showTitle();
    throw exc;
  }
  if (!isEpochActive(state.machine, attempt)) return;
  storage.forget('missing.' + id);
  // The conversation is open: an earlier try's failure line (a read
  // refused while the login was still being published) no longer holds.
  page.clearFailure();
  // The bot first, so the rail's preview of these turns is filed under
  // the conversation's bot, not the one chosen before (both showed the
  // same line, 2026-09-21).
  await ctx.ops.showBot(0, botFetch);
  if (!isEpochActive(state.machine, attempt)) return;
  ctx.ops.render(turns);
  state.scheduleSignature = outcomes(turns);
  composer.setAvailability({disabled: !isBotAvailable(state.machine)});
  void ctx.ops.watch(attempt);
  const loadPanels = () => {
    if (!isEpochActive(state.machine, attempt)) return;
    void ctx.ops.refreshSchedules(attempt);
    void ctx.ops.refreshSkills(attempt);
  };
  if (typeof requestAnimationFrame === 'function' && !document.hidden) {
    requestAnimationFrame(loadPanels);
  } else {
    loadPanels();
  }
}

async function resetBotContext(ctx: ChatContext, botId: string): Promise<void> {
  const {page, state, storage, composer, failure} = ctx;
  // The page clears the draft when the new conversation opens, so nothing can be typed until then.
  composer.setAvailability({canCreate: false, disabled: true});
  page.clearFailure();
  state.dispatch({type: 'STARTUP_SUPERSEDE'});
  composer.setConversation(null);
  try {
    state.pending = null;
    // A reset names the conversation it replaces so its attached skills carry
    // over (ADR 0122, 2026-10-02); the host copies only the same owner's
    // conversation with the same bot.
    const activeBot = currentBotId(state.machine);
    const previous = !botId || botId === activeBot ? state.conversation
      : await ctx.ops.refreshBotConversations(botId).catch(() => null);
    if (botId) state.selectedBot = botId;
    const body = {...(botId ? {bot: botId} : {}), ...(previous && uuid(previous) ? {previous} : {})};
    const created = await ctx.transport.request<string>('create', body);
    if (botId && uuid(created)) ctx.cache.setBotConversation(botId, created);
    await openConversation(ctx, created, true);
    if (!document.querySelector('#agent-settings:not([hidden])')) composer.focus();
    const openedBot = currentBotId(state.machine);
    if (openedBot) storage.remember('preview.' + openedBot, '');
    ctx.ops.renderRail();
  } catch (exc) {
    composer.setConversation(state.conversation);
    failure((exc as Error).message);
    composer.setAvailability({disabled: !isBotAvailable(state.machine)});
  } finally {
    composer.setAvailability({canCreate: !state.machine.stopped});
  }
}

// Open the member's newest conversation with a bot they still have, or the
// default bot's, in place of ``dead``. False when nothing else could open.
// A bot or room the person chose meanwhile wins: the move came seconds after
// a slow load and replaced their first click (2026-10-11).
async function openLive(ctx: ChatContext, dead: string): Promise<boolean> {
  const {state, status, failure} = ctx;
  const attempt = state.machine.epoch;
  const chosen = state.machine.choice;
  const movedOn = () => !isEpochActive(state.machine, attempt) || !isChoiceActive(state.machine, chosen)
    || state.conversation !== dead || roomOpen();
  if (roomOpen()) return false;
  await Promise.all([ctx.ops.refreshBots(), ctx.ops.refreshConversations()]);
  if (movedOn() || !state.knownBots.length) return false;
  const usable = (bot: string | null) => state.knownBots.some(item => item.id === bot && !item.suspended);
  let target = state.recent?.find(item => item.conversation !== dead && usable(item.bot))?.conversation || null;
  // With every bot suspended, "ensure" opened a suspended one.
  const live = state.knownBots.find(item => item.default && !item.suspended)
    || state.knownBots.find(item => !item.suspended);
  if (!target && !live) { failure(NO_LIVE_BOT); return false; }
  try {
    if (!target) target = await ctx.transport.request<string>('ensure', {bot: live!.id});
    if (movedOn() || !uuid(target) || target === dead) return false;
  } catch { return false; }
  try {
    noteMove('agent-gone', dead, target);
    await openConversation(ctx, target);
    return isBotAvailable(state.machine);
  } catch {
    // The failed open had already cleared the page: say so and
    // say what to do, rather than leave it blank.
    if (!state.machine.stopped && state.conversation === null && !roomOpen()) {
      failure(OPEN_FAILED);
      status('Unavailable');
    }
    return false;
  }
}

function bindVisibilityAndRecovery(ctx: ChatContext): number {
  const {state} = ctx;

  // A tab switch fires both visibilitychange and focus: one refresh serves both.
  let visibleRefreshAt = 0;
  const refreshVisibleHistory = () => {
    if (state.machine.stopped || !state.token || document.hidden) return;
    const now = Date.now();
    if (now - visibleRefreshAt < 1000) return;
    visibleRefreshAt = now;
    ctx.ops.comeBack();
    void ctx.ops.refreshConversations();
    void ctx.ops.reconcileActive();
    const activeBot = currentBotId(state.machine);
    if (activeBot) void ctx.ops.refreshBotConversations(activeBot).catch(() => {});
    // The Skills Hub opens in a separate browser. Read the bot's selection
    // when the person returns; the conversation itself need not change.
    if (activeBot && state.knownBots.some(item => item.id === activeBot && !item.shared)) {
      void ctx.ops.refreshSelectedSkills(state.machine.epoch, activeBot, undefined, false, true);
    }
    void ctx.ops.reconcileVisibleTurn(true);
  };
  window.addEventListener('focus', refreshVisibleHistory);
  document.addEventListener('visibilitychange', refreshVisibleHistory);

  // The active conversation is asked on focus and visibility above; the
  // timer only catches a change made elsewhere while this tab stays in
  // front. It asks every 30 s while the person uses this tab, then backs
  // off to 1, 2 and 4 minutes while the tab sits untouched.
  let recoveryTicks = 0;
  let activeGap = 6;
  let lastInput = Date.now();
  const touched = () => {
    lastInput = Date.now();
    if (activeGap > 6) { activeGap = 6; recoveryTicks = Math.min(recoveryTicks, 6); }
  };
  window.addEventListener('keydown', touched, {passive: true});
  window.addEventListener('pointerdown', touched, {passive: true});
  return window.setInterval(() => {
    void ctx.ops.reconcileVisibleTurn();
    if (document.hidden || ++recoveryTicks < activeGap) return;
    recoveryTicks = 0;
    if (Date.now() - lastInput > 60_000) activeGap = Math.min(activeGap * 2, 48);
    void ctx.ops.reconcileActive();
  }, 5000);
}

function bindLifecycleEvents(ctx: ChatContext): void {
  const {page, state, storage, composer, failure, drawHeader} = ctx;

  // /stop and Escape cancel the same turn as Stop in the composer.
  document.addEventListener(RUN_STOP_EVENT, () => {
    void ctx.ops.stopRunning().catch(exc => failure(exc.message));
  });

  // An assistant's rail entry opens its bot, which has no row in the list.
  window.addEventListener('platform:choose-bot', event => {
    const bot = (event as CustomEvent<string>).detail;
    if (!state.machine.stopped && state.knownBots.some(item => item.id === bot)) void ctx.ops.selectBot(bot);
  });

  // An own app's card hands its text to that app's agent; Send starts the turn, Edit only fills the box.
  window.addEventListener('platform:app-ask', event => {
    const detail = (event as CustomEvent<{bot?: string; text?: string; send?: boolean; preserveDraft?: boolean; onResult?: (sent: boolean) => void; handled?: boolean} | null>).detail;
    if (detail) detail.handled = true;
    const bot = detail?.bot ?? '';
    const text = detail?.text;
    const send = detail?.send === true;
    if (state.machine.stopped || typeof text !== 'string' || !state.knownBots.some(item => item.id === bot)) {
      detail?.onResult?.(false);
      return;
    }
    void (async () => {
      try {
        if (currentBotId(state.machine) !== bot) await ctx.ops.selectBot(bot);
        if (state.machine.stopped || currentBotId(state.machine) !== bot) {
          detail?.onResult?.(false);
          return;
        }
        if (send) {
          const sent = await composer.submit(text, detail?.preserveDraft ? {preserveDraft: true} : undefined);
          detail?.onResult?.(sent);
        } else {
          composer.setDraft(detail?.preserveDraft ? mergeEditDraft(composer.getDraft(), text) : text);
          requestAnimationFrame(() => composer.focus());
          detail?.onResult?.(true);
        }
      } catch {
        detail?.onResult?.(false);
      }
    })();
  });

  // A room closed over the chat (ADR 0133): redraw this conversation's header,
  // which the room replaced, and leave a conversation whose bot is gone.
  window.addEventListener('platform-room-closed', () => {
    if (state.machine.stopped) return;
    drawHeader();
    if (state.conversation && isBotMissing(state.machine) && state.token) {
      const dead = state.conversation;
      void openLive(ctx, dead).then(opened => { if (opened) failure(DEAD_BOT_NOTICE); });
    }
  });

  window.addEventListener('hashchange', () => {
    const id = linkedConversation();
    if (state.token && uuid(id) && id !== state.conversation && id !== state.routed) {
      state.pending = null;
      composer.showDraft('');
      page.clearFailure();
      storage.noteTab('followed', id);
      noteMove('link', state.conversation, id);
      // A link followed while the host is still publishing this login (an
      // alert's link, a shared link) is asked again like the
      // start-up open, instead of failing on the first refusal. It
      // stops when another link is followed or another conversation opens.
      const navigation = state.dispatch({type: 'LINK_FOLLOWED'}).followed;
      const current = () => isFollowedActive(state.machine, navigation)
        && (state.conversation === id || linkedConversation() === id);
      void (async () => {
        let target = id;
        try { target = await ctx.transport.activeTarget(id); } catch { /* open the linked conversation itself */ }
        if (!current()) return;
        const result = await ctx.ops.openWithRetry(target, current);
        if (result === 'missing') failure('This conversation is not available to this account.');
        else if (typeof result === 'object') failure(result.message);
      })();
    }
  });

  const recoveryTimer = bindVisibilityAndRecovery(ctx);

  window.addEventListener('platform-signed-out', () => {
    clearChatOnSignOut(ctx);
  });

  window.addEventListener('pagehide', () => {
    state.dispatch({type: 'SHUTDOWN'});
    state.stream?.abort();
    clearSharedChatToken();
    ctx.cache.clear();
    clearInterval(recoveryTimer);
  });
}

export function createLifecycleController(ctx: ChatContext) {
  return {
    signedOut: () => signedOut(ctx),
    open: (id: string) => openConversation(ctx, id),
    newConversation: () => resetBotContext(ctx, ctx.state.selectedBot || currentBotId(ctx.state.machine) || ''),
    resetBotContext: (botId: string) => resetBotContext(ctx, botId),
    openLive: (dead: string) => openLive(ctx, dead),
    bindEvents: () => bindLifecycleEvents(ctx),
  };
}
