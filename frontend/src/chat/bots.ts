/* Agent rail, conversation lists, bot switching, active-context reconciliation, and Getting Started setup. */
import {setAgentLookup} from '../agent-directory';
import {GETTING_STARTED, isGettingStarted, type TemplateRoutine} from '../bot-presets';
import {browserZone} from '../routine-edit';
import {mountBots, type Bot} from '../bots';
import {retry, sleep, type ClientError} from '../client';
import {showToast} from '../toast';
import {setConversationTitle} from '../conversation-title';
import {PageHistory, type Page} from '../history';
import {pruneLibrary} from '../library-store';
import {forgetBotModel} from '../model-pill';
import {rememberConversationAgent} from '../share-agent';
import {PREFETCH_FRESH_MS, type BotLookup} from './cache';
import {
  currentBotId,
  isBotAvailable,
  isBotMissing,
  isChoiceActive,
  isEpochActive,
} from './machine';
import {
  botNamesOf,
  extensionAssistantOpen,
  noteMove,
  roomOpen,
  SENT_HOLD_MS,
  UNAVAILABLE_BOT_MESSAGE,
  uuid,
  type BotsViewHandle,
  type ChatContext,
  type OpenRetryResult,
  type Recent,
} from './types';

type BotsLocal = {
  botsView: BotsViewHandle | null;
  botRead: number;
  listRead: number;
  activeRead: boolean;
  gettingStartedRun: boolean;
  gettingStartedPromise: Promise<void> | null;
  pendingFirstLoginGettingStarted: boolean;
  adminWaitExpired: boolean;
  adminFirstLoginHandled: boolean;
  botRetry: ReturnType<typeof setTimeout> | undefined;
  botListInFlight: Map<string, {rev: number; promise: Promise<string | null>}>;
  botListFreshAt: Map<string, number>;
};

const BOT_LIST_FRESH_MS = 15_000;

// ADR 0202 amendment of 2026-10-21: the open conversation's title, from the server's list.
function showTitle(ctx: ChatContext): void {
  const {state} = ctx;
  const entry = state.conversation ? state.recent?.find(item => item.conversation === state.conversation) : undefined;
  setConversationTitle({
    conversation: state.conversation,
    title: entry ? (typeof entry.title === 'string' ? entry.title : '') : null,
    renamed: entry?.renamed === true,
  });
}

function renderRail(ctx: ChatContext, local: BotsLocal): void {
  const {state, storage} = ctx;
  const activeBot = currentBotId(state.machine);
  // Other panels (the bot panel's Apps view) label items with bot names.
  // ADR 0209 phase 2: an assistant bot's reserved kind, for the page that relays its calls.
  const running = activeBot && state.lastTurns.some(turn => ['queued', 'admitted', 'canceling'].includes(turn.state as string))
    ? [activeBot] : [];
  // `running` also tells the assistant bot relay to look for calls often while an assistant turn runs.
  const detail = {
    bots: state.machine.stopped ? [] : state.knownBots.map(bot => ({
      id: bot.id,
      name: bot.name,
      icon: bot.icon ?? null,
      ...(bot.kind ? {kind: bot.kind} : {}),
    })),
    current: activeBot,
    running,
  };
  const prev = window.__platformBots;
  const same = !!prev && prev.current === detail.current
    && prev.running?.length === detail.running.length && prev.running.every((id, idx) => id === detail.running[idx])
    && prev.bots.length === detail.bots.length
    && prev.bots.every((bot, idx) => {
      const other = detail.bots[idx];
      return bot.id === other.id && bot.name === other.name && bot.icon === other.icon && bot.kind === other.kind;
    });
  window.__platformBots = detail;
  if (!same) window.dispatchEvent(new CustomEvent('platform-bots', {detail}));
  // A title the member chose names the bot's conversation in the list in place of its last line.
  const named = (bot: string) =>
    state.recent?.find(item => item.bot === bot && item.renamed === true && typeof item.title === 'string')?.title;
  local.botsView?.update({
    bots: state.machine.stopped ? [] : state.knownBots,
    current: activeBot,
    running,
    previews: Object.fromEntries(state.knownBots.map(bot => [bot.id, named(bot.id) || storage.recall('preview.' + bot.id) || ''])),
    disabled: state.machine.stopped,
  });
}

async function refreshConversations(ctx: ChatContext, local: BotsLocal): Promise<void> {
  const {state} = ctx;
  const serial = ++local.listRead;
  let items: unknown;
  try { items = await ctx.transport.request('conversations', {}); } catch { return; }
  if (state.machine.stopped || serial !== local.listRead || !Array.isArray(items)) return;
  const now = Date.now();
  state.recent = (items as Recent[]).filter(item => uuid(item?.conversation));
  const seenBots = new Set<string>();
  for (const item of state.recent) {
    if (uuid(item.bot) && !seenBots.has(item.bot)) {
      seenBots.add(item.bot);
      const cachedConv = ctx.cache.getBotConversation(item.bot);
      if (!cachedConv) {
        ctx.cache.seedBotConversation(item.bot, item.conversation);
        local.botListFreshAt.set(item.bot, now);
      } else if (cachedConv === item.conversation) {
        local.botListFreshAt.set(item.bot, now);
      } else {
        local.botListFreshAt.delete(item.bot);
      }
    }
  }
  showTitle(ctx);
  if (state.botsLoaded && !deferGettingStarted(ctx, local)) void startGettingStarted(ctx, local);
}

function refreshBotConversations(ctx: ChatContext, local: BotsLocal, bot: string): Promise<string | null> {
  const {state} = ctx;
  const rev = ctx.cache.getBotConversationRev(bot);
  const existing = local.botListInFlight.get(bot);
  if (existing && existing.rev === rev) return existing.promise;
  let entry!: {rev: number; promise: Promise<string | null>};
  const promise = (async () => {
    const items = await ctx.transport.request('conversations', {bot});
    if (state.machine.stopped || !Array.isArray(items) || ctx.cache.getBotConversationRev(bot) !== rev) return null;
    const valid = (items as Recent[]).filter(item => uuid(item?.conversation) && item.bot === bot);
    state.recent = [...(state.recent || []).filter(item => item.bot !== bot), ...valid];
    const latest = valid[0]?.conversation || null;
    if (latest) ctx.cache.seedBotConversation(bot, latest);
    local.botListFreshAt.set(bot, Date.now());
    showTitle(ctx);
    renderRail(ctx, local);
    return latest;
  })().finally(() => {
    if (local.botListInFlight.get(bot) === entry) local.botListInFlight.delete(bot);
  });
  entry = {rev, promise};
  local.botListInFlight.set(bot, entry);
  return promise;
}

async function reconcileActive(ctx: ChatContext, local: BotsLocal): Promise<void> {
  const {state, composer} = ctx;
  const activeBot = currentBotId(state.machine);
  // Not while the member is choosing another agent. `currentBot` still names the agent
  // they left until the new chat opens, and opening its active conversation then undid the choice.
  if (state.machine.stopped || !state.token || !activeBot || !state.conversation || local.activeRead
      || state.machine.selectingBot || state.selectedBot !== activeBot) return;
  // A move never takes a draft, or a message the member just sent, away from them.
  if (state.pending || composer.hasDraft() || Date.now() - state.lastSentAt < SENT_HOLD_MS) return;
  local.activeRead = true;
  const attempt = state.machine.choice;
  const bot = activeBot;
  const owner = state.conversation;
  const moved = () => !isChoiceActive(state.machine, attempt) || bot !== currentBotId(state.machine) || owner !== state.conversation;
  try {
    const active = (await ctx.transport.activeContexts()).find(row => row.bot === bot);
    if (moved() || !active || active.conversation === owner) return;
    // `currentBot` still names the previous agent until an opening conversation is read,
    // so the open conversation's own agent decides. This check stays within that agent.
    const target = await ctx.transport.activeTarget(owner);
    if (moved() || target === owner) return;
    state.dispatch({type: 'STARTUP_SUPERSEDE'});
    state.pending = null;
    composer.showDraft('');
    noteMove('active-elsewhere', owner, target);
    await ctx.ops.open(target);
  } catch (exc) {
    if ((exc as ClientError).signedOut) ctx.ops.signedOut();
  } finally { local.activeRead = false; }
}

// The current recorded conversation with this bot (null: any bot), or null.
const newestWith = (ctx: ChatContext, bot: string | null) =>
  ctx.state.recent?.find(item => bot === null || item.bot === bot)?.conversation || null;

// The newest conversation whose bot the member still has. A plain visit
// opened the newest one even when its bot was gone, then moved on and
// said so on every visit (2026-10-11). Without a bot list, the newest.
const newestLive = (ctx: ChatContext) => !ctx.state.knownBots.length
  ? newestWith(ctx, null)
  : ctx.state.recent?.find(item => ctx.state.knownBots.some(known => known.id === item.bot && !known.suspended))?.conversation || null;

// Remember a bot choice, never a stale conversation pointer or authority.
const rememberedBot = (ctx: ChatContext) =>
  ctx.state.scope ? ctx.state.knownBots.find(bot => bot.id === ctx.storage.recall('bot') && !bot.suspended) : undefined;

const openingContext = (ctx: ChatContext) => {
  const bot = rememberedBot(ctx);
  return bot ? newestWith(ctx, bot.id) : newestLive(ctx);
};

function startGettingStarted(ctx: ChatContext, local: BotsLocal): Promise<void> | null {
  if (local.gettingStartedPromise) return local.gettingStartedPromise;
  const {page, state} = ctx;
  const url = page.gettingStarted?.due ? page.gettingStarted.url : '';
  if (!url || local.gettingStartedRun || state.machine.stopped) return null;
  const promise = makeGettingStarted(ctx, local).finally(() => {
    if (!local.gettingStartedRun && local.gettingStartedPromise === promise) {
      local.gettingStartedPromise = null;
    }
  });
  local.gettingStartedPromise = promise;
  return promise;
}

const firstLoginTarget = (bots: Bot[]): Bot | undefined =>
  bots.find(bot => bot.kind === 'admin_assistant' && !bot.suspended)
  || bots.find(bot => isGettingStarted(bot) && !bot.suspended);

const deferGettingStarted = (ctx: ChatContext, local: BotsLocal): boolean => {
  const {page, state, storage} = ctx;
  if (!page.adminAssistant || !page.assistantBots || local.adminWaitExpired) return false;
  if (local.adminFirstLoginHandled || local.pendingFirstLoginGettingStarted) return true;
  if (state.conversation) return false;
  if (state.recent !== null && state.recent.length > 0) return false;
  if (state.scope && uuid(storage.recall('bot'))) return false;
  return true;
};

function maybeApplyDelayedFirstLogin(ctx: ChatContext, local: BotsLocal, allowFallback = false): void {
  const {page, state} = ctx;
  if (!local.pendingFirstLoginGettingStarted || state.machine.stopped || state.lastTurns.length !== 0
      || roomOpen() || extensionAssistantOpen()
      || (state.conversation && ctx.storage.draft(state.conversation)?.text.trim())) {
    return;
  }
  const target = !allowFallback && page.adminAssistant && page.assistantBots
    ? state.knownBots.find(bot => bot.kind === 'admin_assistant' && !bot.suspended)
    : firstLoginTarget(state.knownBots);
  if (!target) return;
  if (target.kind === 'admin_assistant') local.adminFirstLoginHandled = true;
  const active = currentBotId(state.machine);
  const defaultId = state.knownBots.find(bot => bot.default)?.id;
  local.pendingFirstLoginGettingStarted = false;
  if (!active || active === defaultId) void selectBot(ctx, local, target.id);
}

async function firstLoginBot(ctx: ChatContext, local: BotsLocal): Promise<Bot | undefined> {
  const {page, state, storage} = ctx;
  if (page.gettingStarted?.due !== true) return undefined;
  if (state.recent === null || state.recent.length > 0) return undefined;
  if (state.scope && uuid(storage.recall('bot'))) return undefined;
  const admin = state.knownBots.find(bot => bot.kind === 'admin_assistant' && !bot.suspended);
  if (admin) {
    local.adminFirstLoginHandled = true;
    return admin;
  }
  if (page.adminAssistant && page.assistantBots) {
    // Outbox publication may add admin_assistant shortly after the first bots read; wait briefly before falling back.
    const deadline = Date.now() + 3000;
    while (!state.machine.stopped && Date.now() < deadline) {
      await sleep(400);
      if (state.machine.stopped) return undefined;
      try { await refreshBots(ctx, local); } catch { continue; }
      if (state.machine.stopped) return undefined;
      const published = state.knownBots.find(bot => bot.kind === 'admin_assistant' && !bot.suspended);
      if (published) {
        local.adminFirstLoginHandled = true;
        return published;
      }
    }
    if (state.machine.stopped) return undefined;
    local.pendingFirstLoginGettingStarted = true;
    void (async () => {
      try {
        for (let i = 0; i < 5 && local.pendingFirstLoginGettingStarted && !state.machine.stopped; i++) {
          await sleep(1500);
          if (!local.pendingFirstLoginGettingStarted || state.machine.stopped) return;
          try { await refreshBots(ctx, local); } catch { continue; }
        }
        if (local.pendingFirstLoginGettingStarted && !state.machine.stopped) {
          local.adminWaitExpired = true;
          const pending = startGettingStarted(ctx, local);
          if (pending) await pending.catch(() => {});
          if (!state.machine.stopped) maybeApplyDelayedFirstLogin(ctx, local, true);
        }
      } finally {
        local.pendingFirstLoginGettingStarted = false;
      }
    })();
    return undefined;
  }
  const pending = startGettingStarted(ctx, local);
  if (pending) {
    let settled = false;
    const tracked = pending.then(() => { settled = true; });
    await Promise.race([tracked, sleep(3000)]);
    if (state.machine.stopped) return undefined;
    if (!settled) {
      local.pendingFirstLoginGettingStarted = true;
      return undefined;
    }
  }
  return firstLoginTarget(state.knownBots);
}

/* Owner, 2026-11-07: a new member gets a "Getting Started" agent beside Assistant, once. The page
 * claims it first, so two open pages make one agent; a member who deletes it does not get it again. The agent's
 * help guides are selected as any template's are, by applyTemplateSkills. A failed claim or create is not
 * tried again: the member can still make the agent from New agent. */
async function makeGettingStarted(ctx: ChatContext, local: BotsLocal): Promise<void> {
  const {page, state} = ctx;
  const url = page.gettingStarted?.due ? page.gettingStarted.url : '';
  if (!url || local.gettingStartedRun || state.machine.stopped) return;
  local.gettingStartedRun = true;
  try {
    const response = await fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': page.csrf},
      body: '{}',
    });
    const value = response.ok && !response.redirected ? await response.json() : null;
    if (value?.claimed !== true || state.machine.stopped) return;
    await ctx.transport.request('bot_create', {
      name: GETTING_STARTED.name,
      instructions: GETTING_STARTED.instructions,
      icon: GETTING_STARTED.icon,
    });
    await refreshBots(ctx, local);
  } catch {
    // Not made: New agent still offers the template.
  } finally {
    if (!(page.adminAssistant && page.assistantBots)) local.pendingFirstLoginGettingStarted = false;
  }
}

async function refreshBots(ctx: ChatContext, local: BotsLocal): Promise<void> {
  const {page, state, drawHeader} = ctx;
  const serial = ++local.botRead;
  let bots: unknown;
  try { bots = await ctx.transport.request('bots', {}); } catch { return; }
  if (state.machine.stopped || serial !== local.botRead || !Array.isArray(bots)) return;
  // An assistant bot shows only while the shell offers the assistant bots; the edge lists one only then too.
  state.knownBots = (bots as Bot[]).filter(bot => page.assistantBots || !bot.kind);
  state.botsLoaded = true;
  if (!state.knownBots.some(bot => bot.id === state.selectedBot)) {
    state.selectedBot = state.knownBots.find(bot => bot.default)?.id || state.knownBots[0]?.id || '';
  }
  const section = page.botsSection;
  if (section && !section.classList.contains('drawer')) section.hidden = false;
  renderRail(ctx, local);
  maybeApplyDelayedFirstLogin(ctx, local);
  // A rename shows in the header at once, not only once the bot is reopened (GUI sweep).
  const activeBot = currentBotId(state.machine);
  const shown = isBotAvailable(state.machine) ? state.knownBots.find(bot => bot.id === activeBot) : undefined;
  if (shown && shown.name && (state.header.name !== null || isBotAvailable(state.machine)) && shown.name !== state.header.name) {
    state.header = {name: shown.name, caption: 'Cloud computer'};
    drawHeader();
  }
  if (state.conversation) {
    ctx.views.view.update(state.conversation, state.lastTurns, typeof state.pages?.before === 'number', botNamesOf(state.knownBots), state.header.name, false, activeBot);
  }
  ctx.views.skillsView?.changed();
  void ctx.ops.applyTemplateSkills();
  if (!deferGettingStarted(ctx, local)) void startGettingStarted(ctx, local);
}

// Open a conversation, asking again while the host is still publishing this
// login: it refuses every read for a few seconds after a restart. Not-found
// counts as missing only after the grace period; other refusals give up
// after about twenty tries. ``current`` ends the tries when the person has
// moved on.
async function openWithRetry(ctx: ChatContext, target: string, current: () => boolean): Promise<OpenRetryResult> {
  const {state, storage, status} = ctx;
  for (let i = 0; !state.machine.stopped && current(); i++) {
    try { await ctx.ops.open(target); return 'opened'; }
    catch (exc) {
      const error = exc as ClientError;
      if (!current()) return 'stopped';
      if (error.signedOut) return error;
      if (error.status === 404 && storage.missingLongEnough(target)) return 'missing';
      if (error.status !== 404 && i >= 20) return error;
      status(error.status === 404 ? 'Opening your saved conversation…'
        : i < 20 ? 'Connecting to your conversations…' : 'Still waiting for chat access…');
      await sleep(1000);
    }
  }
  return 'stopped';
}

async function chooseBot(ctx: ChatContext, local: BotsLocal, id: string): Promise<void> {
  const {page, state, storage, composer, failure} = ctx;
  local.pendingFirstLoginGettingStarted = false;
  if (id === currentBotId(state.machine) && state.conversation) return;
  const attempt = state.dispatch({type: 'BOT_CHOICE_START', botId: id}).choice;
  page.clearFailure();
  state.pending = null;
  state.selectedBot = id;
  const busy = (error: ClientError, tries: number) =>
    error.status === 503 && tries < 5 ? Math.min(2000, 500 * 2 ** tries) : null;
  const going = () => isChoiceActive(state.machine, attempt);
  // Fast path: when we already know this agent's active conversation from this session,
  // open it immediately (instant cache hit if warm, 1 parallel RTT if cold) while
  // confirming the server's latest conversation for this agent in the background.
  const known = ctx.cache.getBotConversation(id) || newestWith(ctx, id);
  if (uuid(known)) {
    const freshAt = local.botListFreshAt.get(id) ?? 0;
    const listFresh = Date.now() - freshAt < BOT_LIST_FRESH_MS;
    const bgRefresh = listFresh
      ? null
      : retry(() => refreshBotConversations(ctx, local, id), {delay: busy, active: going}).catch(() => null);
    const result = await openWithRetry(ctx, known, () => attempt === state.machine.choice);
    if (!isChoiceActive(state.machine, attempt)) return;
    if (result === 'missing') {
      storage.forget('missing.' + known);
      ctx.cache.deleteConversation(known);
      const latest = await (bgRefresh ?? retry(() => refreshBotConversations(ctx, local, id), {delay: busy, active: going}).catch(() => null));
      if (!isChoiceActive(state.machine, attempt)) return;
      if (uuid(latest) && latest !== known) {
        const retryResult = await openWithRetry(ctx, latest, () => attempt === state.machine.choice);
        if (!isChoiceActive(state.machine, attempt)) return;
        if (retryResult === 'missing') {
          storage.forget('missing.' + latest);
          ctx.cache.deleteConversation(latest);
          ctx.cache.deleteBotConversation(id);
        } else {
          if (typeof retryResult === 'object') failure(retryResult.message);
          return;
        }
      } else if (ctx.cache.getBotConversation(id) === known) {
        ctx.cache.deleteBotConversation(id);
      }
      showToast('The remembered conversation with this agent is no longer available; a new one was started.', {tone: 'info', dedupeKey: 'conv-reset'});
      try {
        const created = await ctx.transport.request<string>('create', {bot: id});
        if (!isChoiceActive(state.machine, attempt)) return;
        if (uuid(created)) ctx.cache.setBotConversation(id, created);
        await ctx.ops.open(created);
      } catch (again) { if (going()) failure((again as Error).message); }
      return;
    }
    if (typeof result === 'object') { failure(result.message); return; }
    if (bgRefresh) void bgRefresh.then(async latest => {
      if (!uuid(latest) || latest === known || !going()
          || state.selectedBot !== id || state.conversation !== known
          || state.pending || composer.hasDraft()) return;
      const switched = await openWithRetry(ctx, latest, going).catch(err => ({
        message: (err as Error).message || 'Unable to open this conversation.',
      }));
      if (!going() || state.selectedBot !== id) return;
      if (switched === 'missing') {
        storage.forget('missing.' + latest);
        ctx.cache.deleteConversation(latest);
        ctx.cache.deleteBotConversation(id);
      } else if (typeof switched === 'object') {
        failure(switched.message);
      }
    });
    return;
  }
  let latest: string | null;
  try { latest = await retry(() => refreshBotConversations(ctx, local, id), {delay: busy, active: going}); }
  catch (exc) { if (going()) failure((exc as Error).message); return; }
  if (!isChoiceActive(state.machine, attempt)) return;
  const saved = latest;
  if (!uuid(saved)) {
    try {
      const created = await retry(() => ctx.transport.request<string>('ensure', {bot: id}), {delay: busy, active: going});
      if (!isChoiceActive(state.machine, attempt)) return;
      if (uuid(created)) ctx.cache.setBotConversation(id, created);
      await ctx.ops.open(created);
      composer.focus();
    } catch (exc) {
      if (going()) failure((exc as Error).message);
    }
    return;
  }
  // The remembered conversation is forgotten only when the host keeps
  // saying it does not have it for a minute. Any other refusal keeps
  // the pointer: while a restarted host is still publishing this login
  // it refuses every read, and forgetting on that refusal replaced the
  // bot's conversation with an empty one on each restart (2026-09-20).
  const result = await openWithRetry(ctx, saved, () => attempt === state.machine.choice);
  if (result === 'missing') {
    storage.forget('missing.' + saved);
    ctx.cache.deleteConversation(saved);
    ctx.cache.deleteBotConversation(id);
    showToast('The remembered conversation with this agent is no longer available; a new one was started.', {tone: 'info', dedupeKey: 'conv-reset'});
    try {
      const created = await ctx.transport.request<string>('create', {bot: id});
      if (uuid(created)) ctx.cache.setBotConversation(id, created);
      await ctx.ops.open(created);
    } catch (again) { failure((again as Error).message); }
  } else if (typeof result === 'object') {
    failure(result.message);
  }
}

function prefetchBot(ctx: ChatContext, id: string): void {
  const {state} = ctx;
  if (state.machine.stopped || !state.token || id === currentBotId(state.machine) || state.machine.selectingBot === id) return;
  const bot = state.knownBots.find(item => item.id === id);
  if (!bot || bot.suspended) return;
  const conv = ctx.cache.getBotConversation(id) || newestWith(ctx, id);
  if (!uuid(conv)) return;
  const existing = ctx.cache.getConversation(conv);
  if (existing && Date.now() - existing.updatedAt < PREFETCH_FRESH_MS) return;
  if (ctx.cache.getPrefetch(conv)) return;
  let prefetchedResume = '';
  const pagePromise = ctx.transport.request<Page>(
    'history_page',
    {conversation: conv, before: null, limit: 50},
    true,
    undefined,
    response => {
      const header = response.headers.get('X-Chat-Resume')?.trim();
      if (header) {
        prefetchedResume = header;
        ctx.cache.setResumePrefetch(conv, header);
      }
    },
  );
  ctx.cache.setPrefetch(conv, pagePromise);
  let botPromise = ctx.cache.getBotMetaPrefetch(conv);
  if (!botPromise) {
    botPromise = ctx.transport.request<BotLookup | null>('conversation_bot', {conversation: conv});
    ctx.cache.setBotMetaPrefetch(conv, botPromise);
    const trackedBot = botPromise;
    void trackedBot.catch(() => {
      if (ctx.cache.getBotMetaPrefetch(conv) === trackedBot) ctx.cache.deleteBotMetaPrefetch(conv);
    });
  }
  const activeBotPromise = botPromise;
  void pagePromise.then(async data => {
    if (state.machine.stopped || state.conversation === conv || ctx.cache.getPrefetch(conv) !== pagePromise) return;
    const pages = new PageHistory(before => {
      if (state.machine.stopped || state.conversation !== conv) throw new DOMException('Conversation changed.', 'AbortError');
      return ctx.transport.request('history_page', {conversation: conv, before, limit: 50});
    });
    await pages.snapshot(data);
    if (state.machine.stopped || state.conversation === conv || ctx.cache.getPrefetch(conv) !== pagePromise) return;
    let looked: BotLookup | null;
    try {
      looked = await activeBotPromise;
    } catch (err) {
      if ((err as ClientError)?.status === 404) ctx.cache.deleteConversation(conv);
      return;
    }
    if (state.machine.stopped || state.conversation === conv || ctx.cache.getPrefetch(conv) !== pagePromise) return;
    if (!looked) return;
    const current = ctx.cache.getConversation(conv);
    const lookedId = looked.bot || looked.id || null;
    const resolvedName = looked.name
      || state.knownBots.find(item => item.id === lookedId)?.name
      || (lookedId ? null : state.knownBots.find(item => item.default)?.name ?? null);
    const botMeta = {
      bot: lookedId,
      name: resolvedName ?? '',
      computerOnDemand: looked.computer_on_demand === true,
    };
    ctx.cache.setConversation(conv, {
      pages,
      turns: pages.turns,
      resumeToken: prefetchedResume || current?.resumeToken || '',
      botMeta,
      schedules: current?.schedules ?? null,
      attachedSkills: current?.attachedSkills ?? null,
      updatedAt: Date.now(),
    });
    ctx.cache.deleteResumePrefetch(conv);
  }).catch(() => {}).finally(() => {
    if (ctx.cache.getPrefetch(conv) === pagePromise) {
      ctx.cache.deletePrefetch(conv);
      ctx.cache.deleteResumePrefetch(conv);
    }
    if (ctx.cache.getBotMetaPrefetch(conv) === activeBotPromise) ctx.cache.deleteBotMetaPrefetch(conv);
  });
}

function fetchConversationBot(ctx: ChatContext, owner: string): Promise<BotLookup | null> {
  const prefetched = ctx.cache.getBotMetaPrefetch(owner);
  if (prefetched) {
    ctx.cache.deleteBotMetaPrefetch(owner);
    return prefetched;
  }
  return ctx.transport.request<BotLookup | null>('conversation_bot', {conversation: owner});
}

async function selectBot(ctx: ChatContext, local: BotsLocal, id: string): Promise<void> {
  const {state} = ctx;
  if (state.machine.stopped || state.machine.selectingBot === id) return;
  state.dispatch({type: 'BOT_SELECT_START', botId: id});
  try { await chooseBot(ctx, local, id); }
  finally { state.dispatch({type: 'BOT_SELECT_END', botId: id}); }
}

async function showBot(
  ctx: ChatContext,
  local: BotsLocal,
  tries = 0,
  prefetched?: Promise<BotLookup | null>,
): Promise<void> {
  const {page, state, storage, composer, failure, drawHeader} = ctx;
  const owner = state.conversation;
  const attempt = state.machine.epoch;
  clearTimeout(local.botRetry);
  try {
    const bot = await (prefetched ?? (owner ? fetchConversationBot(ctx, owner) : Promise.resolve(null)));
    if (!isEpochActive(state.machine, attempt) || !bot) return;
    // The reply names the bot as ``bot`` (its version as ``bot_version``).
    const id = bot.bot || bot.id || null;
    const listedName = state.knownBots.find(item => item.id === id)?.name
      ?? (id ? null : state.knownBots.find(item => item.default)?.name ?? null);
    const resolvedName = bot.name || listedName;
    if (tries) { page.clearFailure(); composer.setAvailability({disabled: false}); }
    state.dispatch({
      type: 'BOT_AVAILABLE',
      botId: id,
      computerOnDemand: bot.computer_on_demand === true,
    });
    if (owner) {
      ctx.cache.patchConversation(owner, {
        botMeta: {bot: id, name: resolvedName ?? '', computerOnDemand: bot.computer_on_demand === true},
        updatedAt: Date.now(),
      });
    }
    if (owner && uuid(id)) {
      rememberConversationAgent(owner, id); // A share from it names its agent.
      ctx.cache.seedBotConversation(id, owner);
    }
    if (state.scope && uuid(id)) storage.remember('bot', id);
    state.header = {name: resolvedName, caption: 'Cloud computer'};
    drawHeader();
    if (id) {
      state.selectedBot = id;
      const freshAt = local.botListFreshAt.get(id) ?? 0;
      if (!local.botListInFlight.has(id) && Date.now() - freshAt >= BOT_LIST_FRESH_MS) {
        void refreshBotConversations(ctx, local, id).catch(() => {});
      }
    }
    renderRail(ctx, local);
    if (state.botsLoaded && !deferGettingStarted(ctx, local)) void startGettingStarted(ctx, local);
  } catch (exc) {
    if (!isEpochActive(state.machine, attempt)) return;
    if ((exc as ClientError).status === 404) {
      state.dispatch({type: 'BOT_MISSING'});
      if (owner) ctx.cache.deleteConversation(owner);
    } else {
      state.dispatch({type: 'BOT_LOADING', hintBotId: null});
    }
    state.header = {name: null, caption: 'Cloud computer'};
    drawHeader();
    composer.setAvailability({disabled: true});
    if (isBotMissing(state.machine) || (exc as ClientError).signedOut) {
      failure(isBotMissing(state.machine) ? UNAVAILABLE_BOT_MESSAGE : (exc as Error).message);
      return;
    }
    failure('The agent for this conversation could not be checked. Trying again… Your saved history is retained.');
    local.botRetry = setTimeout(() => {
      if (isEpochActive(state.machine, attempt) && state.conversation === owner) void showBot(ctx, local, tries + 1);
    }, Math.min(30_000, 1000 * 2 ** Math.min(tries, 5)));
  }
}

export function createBotsController(ctx: ChatContext) {
  const {page, state} = ctx;
  const local: BotsLocal = {
    botsView: null,
    botRead: 0,
    listRead: 0,
    activeRead: false,
    gettingStartedRun: false,
    gettingStartedPromise: null,
    pendingFirstLoginGettingStarted: false,
    adminWaitExpired: false,
    adminFirstLoginHandled: false,
    botRetry: undefined,
    botListInFlight: new Map(),
    botListFreshAt: new Map(),
  };

  const botsView = mountBots({
    computerSetup: page.computerSetup,
    choose: (id: string) => selectBot(ctx, local, id),
    prefetch: (id: string) => prefetchBot(ctx, id),
    reset: (botId: string) => ctx.ops.resetBotContext(botId),
    seedTemplateRoutines: async (botId: string, routines: readonly TemplateRoutine[]) => {
      if (state.machine.stopped || !routines.length) return 0;
      const conversation = await ctx.transport.request<string>('ensure', {bot: botId});
      if (typeof conversation !== 'string' || !conversation) return 0;
      const zone = browserZone();
      let created = 0;
      for (const routine of routines) {
        const spec = {
          name: routine.name,
          prompt: routine.prompt,
          calendar: {
            weekdays: [...routine.weekdays],
            start_local: routine.start_local,
            end_local: routine.end_local ?? routine.start_local,
            timezone: zone,
          },
          ...(routine.every ? {every: routine.every} : {}),
        };
        const result = await ctx.transport.request<{saved?: boolean}>('schedule_create_paused', {
          conversation, spec, timezone: zone,
        });
        if (result?.saved) created++;
      }
      if (botId === currentBotId(state.machine) && !state.machine.stopped) {
        void ctx.ops.refreshSchedules(state.machine.epoch);
      }
      return created;
    },
    memoryCapture: async (bot, on) => {
      const result = await ctx.transport.request<{on?: unknown} | null>('bot_memory_capture', {bot, ...(on === undefined ? {} : {on})});
      if (typeof result?.on !== 'boolean') throw new Error('The choice could not be read.');
      return result.on;
    },
    mutate: async (action, payload) => {
      if (state.machine.stopped) throw new Error('Signed out.');
      const activeBot = currentBotId(state.machine);
      const deletingOpen = action === 'bot_delete'
        && (payload.bot === activeBot || payload.bot === state.selectedBot);
      const result = await ctx.transport.request(action, payload);
      // A deleted agent's model pick would keep one of the member's places for its own model.
      if (action === 'bot_delete' && typeof payload.bot === 'string') {
        void forgetBotModel(payload.bot);
        void pruneLibrary({kind: 'bot', bot: payload.bot});
        const conv = ctx.cache.getBotConversation(payload.bot);
        if (conv) {
          void pruneLibrary({kind: 'chat', conversation: conv});
          ctx.cache.deleteConversation(conv);
        }
        ctx.cache.deleteBotConversation(payload.bot);
        ctx.cache.deleteBotSkills(payload.bot);
      }
      await refreshBots(ctx, local);
      if (deletingOpen) {
        const fallback = state.knownBots.find(bot => bot.default)?.id || state.knownBots[0]?.id;
        if (fallback && fallback !== payload.bot) void selectBot(ctx, local, fallback);
      }
      return result;
    },
  });
  local.botsView = botsView;

  // The computer pane names the agent whose turn Take control would stop.
  setAgentLookup(async id => {
    const context = await ctx.transport.request('conversation_bot', {conversation: id}) as {bot: string | null};
    const listed = state.knownBots.find(item => context.bot ? item.id === context.bot : item.default === true);
    return listed ? {name: listed.name, current: () => listed.id === currentBotId(state.machine)} : null;
  });

  return {
    botsView,
    refreshConversations: () => refreshConversations(ctx, local),
    showTitle: () => showTitle(ctx),
    refreshBotConversations: (bot: string) => refreshBotConversations(ctx, local, bot),
    reconcileActive: () => reconcileActive(ctx, local),
    newestLive: () => newestLive(ctx),
    rememberedBot: () => rememberedBot(ctx),
    firstLoginBot: () => firstLoginBot(ctx, local),
    openingContext: () => openingContext(ctx),
    refreshBots: () => refreshBots(ctx, local),
    renderRail: () => renderRail(ctx, local),
    selectBot: (id: string) => selectBot(ctx, local, id),
    prefetchBot: (id: string) => prefetchBot(ctx, id),
    fetchConversationBot: (owner: string) => fetchConversationBot(ctx, owner),
    openWithRetry: (target: string, current: () => boolean) => openWithRetry(ctx, target, current),
    showBot: (tries = 0, prefetched?: Promise<BotLookup | null>) => showBot(ctx, local, tries, prefetched),
  };
}
