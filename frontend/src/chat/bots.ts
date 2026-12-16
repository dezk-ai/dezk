/* Agent rail, conversation lists, bot switching, active-context reconciliation, and Getting Started setup. */
import {setAgentLookup} from '../agent-directory';
import {GETTING_STARTED} from '../bot-presets';
import {mountBots, type Bot} from '../bots';
import {retry, sleep, type ClientError} from '../client';
import {setConversationTitle} from '../conversation-title';
import {forgetBotModel} from '../model-pill';
import {rememberConversationAgent} from '../share-agent';
import {
  botNamesOf,
  noteMove,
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
  botRetry: ReturnType<typeof setTimeout> | undefined;
};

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
  // Other panels (the bot panel's Apps view) label items with bot names.
  // ADR 0209 phase 2: an assistant bot's reserved kind, for the page that relays its calls.
  const running = state.currentBot && state.lastTurns.some(turn => ['queued', 'admitted', 'canceling'].includes(turn.state as string))
    ? [state.currentBot] : [];
  // `running` also tells the assistant bot relay to look for calls often while an assistant turn runs.
  const detail = {
    bots: state.stopped ? [] : state.knownBots.map(bot => ({
      id: bot.id,
      name: bot.name,
      icon: bot.icon ?? null,
      ...(bot.kind ? {kind: bot.kind} : {}),
    })),
    current: state.currentBot,
    running,
  };
  window.__platformBots = detail;
  window.dispatchEvent(new CustomEvent('platform-bots', {detail}));
  // A title the member chose names the bot's conversation in the list in place of its last line.
  const named = (bot: string) =>
    state.recent?.find(item => item.bot === bot && item.renamed === true && typeof item.title === 'string')?.title;
  local.botsView?.update({
    bots: state.stopped ? [] : state.knownBots,
    current: state.currentBot,
    running,
    previews: Object.fromEntries(state.knownBots.map(bot => [bot.id, named(bot.id) || storage.recall('preview.' + bot.id) || ''])),
    disabled: state.stopped,
  });
}

async function refreshConversations(ctx: ChatContext, local: BotsLocal): Promise<void> {
  const {state} = ctx;
  const serial = ++local.listRead;
  let items: unknown;
  try { items = await ctx.transport.request('conversations', {}); } catch { return; }
  if (state.stopped || serial !== local.listRead || !Array.isArray(items)) return;
  state.recent = (items as Recent[]).filter(item => uuid(item?.conversation));
  showTitle(ctx);
}

async function refreshBotConversations(ctx: ChatContext, local: BotsLocal, bot: string): Promise<string | null> {
  const {state} = ctx;
  const items = await ctx.transport.request('conversations', {bot});
  if (state.stopped || !Array.isArray(items)) return null;
  const valid = (items as Recent[]).filter(item => uuid(item?.conversation) && item.bot === bot);
  state.recent = [...(state.recent || []).filter(item => item.bot !== bot), ...valid];
  showTitle(ctx);
  renderRail(ctx, local);
  return valid[0]?.conversation || null;
}

async function reconcileActive(ctx: ChatContext, local: BotsLocal): Promise<void> {
  const {state, composer} = ctx;
  // Not while the member is choosing another agent. `currentBot` still names the agent
  // they left until the new chat opens, and opening its active conversation then undid the choice.
  if (state.stopped || !state.token || !state.currentBot || !state.conversation || local.activeRead
      || state.selectingBot || state.selectedBot !== state.currentBot) return;
  // A move never takes a draft, or a message the member just sent, away from them.
  if (state.pending || composer.hasDraft() || Date.now() - state.lastSentAt < SENT_HOLD_MS) return;
  local.activeRead = true;
  const attempt = state.choice;
  const bot = state.currentBot;
  const owner = state.conversation;
  const moved = () => state.stopped || attempt !== state.choice || bot !== state.currentBot || owner !== state.conversation;
  try {
    const active = (await ctx.transport.activeContexts()).find(row => row.bot === bot);
    if (moved() || !active || active.conversation === owner) return;
    // `currentBot` still names the previous agent until an opening conversation is read,
    // so the open conversation's own agent decides. This check stays within that agent.
    const target = await ctx.transport.activeTarget(owner);
    if (moved() || target === owner) return;
    state.superseded = true;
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

/* Owner, 2026-11-07: a new member gets a "Getting Started" agent beside Assistant, once. The page
 * claims it first, so two open pages make one agent; a member who deletes it does not get it again. The agent's
 * help guides are selected as any template's are, by applyTemplateSkills. A failed claim or create is not
 * tried again: the member can still make the agent from New agent. */
async function makeGettingStarted(ctx: ChatContext, local: BotsLocal): Promise<void> {
  const {page, state} = ctx;
  const url = page.gettingStarted?.due ? page.gettingStarted.url : '';
  if (!url || local.gettingStartedRun || state.stopped) return;
  local.gettingStartedRun = true;
  try {
    const response = await fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': page.csrf},
      body: '{}',
    });
    const value = response.ok && !response.redirected ? await response.json() : null;
    if (value?.claimed !== true || state.stopped) return;
    await ctx.transport.request('bot_create', {
      name: GETTING_STARTED.name,
      instructions: GETTING_STARTED.instructions,
      icon: GETTING_STARTED.icon,
    });
    await refreshBots(ctx, local);
  } catch {
    // Not made: New agent still offers the template.
  }
}

async function refreshBots(ctx: ChatContext, local: BotsLocal): Promise<void> {
  const {page, state, drawHeader} = ctx;
  const serial = ++local.botRead;
  let bots: unknown;
  try { bots = await ctx.transport.request('bots', {}); } catch { return; }
  if (state.stopped || serial !== local.botRead || !Array.isArray(bots)) return;
  // An assistant bot shows only while the shell offers the assistant bots; the edge lists one only then too.
  state.knownBots = (bots as Bot[]).filter(bot => page.assistantBots || !bot.kind);
  state.botsLoaded = true;
  if (!state.knownBots.some(bot => bot.id === state.selectedBot)) {
    state.selectedBot = state.knownBots.find(bot => bot.default)?.id || state.knownBots[0]?.id || '';
  }
  const section = page.botsSection;
  if (section && !section.classList.contains('drawer')) section.hidden = false;
  renderRail(ctx, local);
  // A rename shows in the header at once, not only once the bot is reopened (GUI sweep).
  const shown = state.conversationBotAvailable ? state.knownBots.find(bot => bot.id === state.currentBot) : undefined;
  if (shown && state.header.name !== null && shown.name !== state.header.name) {
    state.header = {name: shown.name, caption: 'Cloud computer'};
    drawHeader();
  }
  if (state.conversation) {
    ctx.views.view.update(state.conversation, state.lastTurns, typeof state.pages?.before === 'number', botNamesOf(state.knownBots), state.header.name);
  }
  ctx.views.skillsView?.changed();
  void ctx.ops.applyTemplateSkills();
  void makeGettingStarted(ctx, local);
}

// Open a conversation, asking again while the host is still publishing this
// login: it refuses every read for a few seconds after a restart. Not-found
// counts as missing only after the grace period; other refusals give up
// after about twenty tries. ``current`` ends the tries when the person has
// moved on.
async function openWithRetry(ctx: ChatContext, target: string, current: () => boolean): Promise<OpenRetryResult> {
  const {state, storage, status} = ctx;
  for (let i = 0; !state.stopped && current(); i++) {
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
  if (id === state.currentBot && state.conversation) return;
  state.superseded = true;
  const attempt = ++state.choice;
  page.clearFailure();
  state.pending = null;
  state.selectedBot = id;
  let latest: string | null;
  // A moment of 503 (the host renews its node authority after an agent's model is set, for example)
  // is tried again while this choice stands, instead of ending on "Chat is unavailable".
  const busy = (error: ClientError, tries: number) =>
    error.status === 503 && tries < 5 ? Math.min(2000, 500 * 2 ** tries) : null;
  const going = () => !state.stopped && attempt === state.choice;
  try { latest = await retry(() => refreshBotConversations(ctx, local, id), {delay: busy, active: going}); }
  catch (exc) { if (going()) failure((exc as Error).message); return; }
  if (state.stopped || attempt !== state.choice) return;
  const saved = latest;
  if (!uuid(saved)) {
    try {
      const created = await retry(() => ctx.transport.request<string>('ensure', {bot: id}), {delay: busy, active: going});
      if (state.stopped || attempt !== state.choice) return;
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
  const result = await openWithRetry(ctx, saved, () => attempt === state.choice);
  if (result === 'missing') {
    storage.forget('missing.' + saved);
    failure('The remembered conversation with this agent is no longer available; a new one was started.');
    try { await ctx.ops.open(await ctx.transport.request<string>('create', {bot: id})); }
    catch (again) { failure((again as Error).message); }
  } else if (typeof result === 'object') {
    failure(result.message);
  }
}

async function selectBot(ctx: ChatContext, local: BotsLocal, id: string): Promise<void> {
  const {state} = ctx;
  if (state.stopped || state.selectingBot === id) return;
  state.selectingBot = id;
  try { await chooseBot(ctx, local, id); }
  finally { if (state.selectingBot === id) state.selectingBot = null; }
}

async function showBot(ctx: ChatContext, local: BotsLocal, tries = 0): Promise<void> {
  const {page, state, storage, composer, failure, drawHeader} = ctx;
  const owner = state.conversation;
  const attempt = state.epoch;
  clearTimeout(local.botRetry);
  try {
    const bot = await ctx.transport.request<{bot?: string | null; id?: string | null; name: string; computer_on_demand?: boolean} | null>(
      'conversation_bot',
      {conversation: owner},
    );
    if (state.stopped || attempt !== state.epoch || !bot) return;
    // The reply names the bot as ``bot`` (its version as ``bot_version``).
    const id = bot.bot || bot.id || null;
    if (tries) { page.clearFailure(); composer.setAvailability({disabled: false}); }
    state.conversationBotAvailable = true;
    state.conversationBotMissing = false;
    state.computerOnDemand = bot.computer_on_demand === true;
    state.currentBot = id;
    if (owner && uuid(id)) rememberConversationAgent(owner, id); // A share from it names its agent.
    if (state.scope && uuid(id)) storage.remember('bot', id);
    state.header = {name: bot.name, caption: 'Cloud computer'};
    drawHeader();
    if (id) { state.selectedBot = id; void refreshBotConversations(ctx, local, id).catch(() => {}); }
    renderRail(ctx, local);
  } catch (exc) {
    if (attempt !== state.epoch || state.stopped) return;
    state.conversationBotAvailable = false;
    state.currentBot = null;
    state.computerOnDemand = false;
    state.conversationBotMissing = (exc as ClientError).status === 404;
    state.header = {name: null, caption: 'Cloud computer'};
    drawHeader();
    composer.setAvailability({disabled: true});
    if (state.conversationBotMissing || (exc as ClientError).signedOut) {
      failure(state.conversationBotMissing ? UNAVAILABLE_BOT_MESSAGE : (exc as Error).message);
      return;
    }
    failure('The agent for this conversation could not be checked. Trying again… Your saved history is retained.');
    local.botRetry = setTimeout(() => {
      if (!state.stopped && attempt === state.epoch && state.conversation === owner) void showBot(ctx, local, tries + 1);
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
    botRetry: undefined,
  };

  const botsView = mountBots({
    computerSetup: page.computerSetup,
    choose: (id: string) => selectBot(ctx, local, id),
    reset: (botId: string) => ctx.ops.resetBotContext(botId),
    mutate: async (action, payload) => {
      if (state.stopped) throw new Error('Signed out.');
      const deletingOpen = action === 'bot_delete'
        && (payload.bot === state.currentBot || payload.bot === state.selectedBot);
      const result = await ctx.transport.request(action, payload);
      // A deleted agent's model pick would keep one of the member's places for its own model.
      if (action === 'bot_delete' && typeof payload.bot === 'string') void forgetBotModel(payload.bot);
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
    return listed ? {name: listed.name, current: () => listed.id === state.currentBot} : null;
  });

  return {
    botsView,
    refreshConversations: () => refreshConversations(ctx, local),
    showTitle: () => showTitle(ctx),
    refreshBotConversations: (bot: string) => refreshBotConversations(ctx, local, bot),
    reconcileActive: () => reconcileActive(ctx, local),
    newestLive: () => newestLive(ctx),
    rememberedBot: () => rememberedBot(ctx),
    openingContext: () => openingContext(ctx),
    refreshBots: () => refreshBots(ctx, local),
    renderRail: () => renderRail(ctx, local),
    selectBot: (id: string) => selectBot(ctx, local, id),
    openWithRetry: (target: string, current: () => boolean) => openWithRetry(ctx, target, current),
    showBot: (tries = 0) => showBot(ctx, local, tries),
  };
}
