/* Conversation and agent skills controller: drawer actions, skill commands, revision updates, and repairs. */
import {CommandRefused, setSkillAttacher, setSkillCommands} from '../chat-commands';
import {knownPersonalSkills, subscribePersonalSkills, type PersonalSelection} from '../personal-skills';
import {readCatalogSkillText, type SkillScope} from '../skill-pane';
import {mountSkills, type PublicSearch, type Skill} from '../skills';
import {createCatalogSkills} from './catalog-skills';
import {currentBotId, isEpochActive} from './machine';
import type {CatalogSkill, ChatContext, SkillsViewHandle} from './types';

type CommandSkills = {
  attached: Skill[];
  personal: PersonalSelection[];
  selected: Skill[];
  owned: boolean;
};

type SkillsLocal = {
  catalog: ReturnType<typeof createCatalogSkills>;
  skillsView: SkillsViewHandle | null;
  skillRead: number;
  selectedSkillRead: number;
  commandScope: string;
  commandSkills: CommandSkills;
  skillUpdateTargets: Map<string, CatalogSkill>;
  repairTried: Set<string>;
};

function publishSkillCommands(local: SkillsLocal, change: Partial<CommandSkills>): void {
  local.commandSkills = {...local.commandSkills, ...change};
  const known = local.commandSkills.owned ? knownPersonalSkills() || [] : [];
  setSkillCommands([
    ...local.commandSkills.attached.map(skill => ({
      name: skill.name,
      description: skill.description,
      kind: skill.source === 'personal' ? 'personal' as const : 'catalog' as const,
    })),
    ...local.commandSkills.personal.map(item => ({name: item.name, description: item.description, kind: 'personal' as const})),
    ...local.commandSkills.selected.map(skill => ({name: skill.name, description: skill.description, kind: 'catalog' as const})),
    ...known.filter(item => item.state === 'ok').map(item => ({
      name: item.name,
      description: item.description,
      kind: 'personal' as const,
      attaches: true,
    })),
  ]);
}

type UpdateCacheEntry = {updates: Map<string, CatalogSkill>; at: number};
const UPDATE_CACHE_TTL_MS = 30_000;
const MAX_UPDATE_CACHE = 32;
const updateCache = new Map<string, UpdateCacheEntry>();
let updateCacheGen = 0;

function clearUpdateCache() {
  updateCacheGen++;
  updateCache.clear();
}

if (typeof window !== 'undefined') {
  window.addEventListener('platform-signed-out', clearUpdateCache);
  window.addEventListener('pagehide', clearUpdateCache);
}

/* Owner decision: an agent keeps its selected revision until its owner chooses a newer one, so a
 * catalog change never alters an agent by itself. The target stays in the selected skill's own scope. The
 * content service checks the selection. A failed read shows no button. */
async function skillUpdates(items: Skill[], fresh = false): Promise<Map<string, CatalogSkill>> {
  const pinned = new Map(items.flatMap(item => {
    const revision = /@(\d+)$/.exec(item.identifier)?.[1];
    return revision && (item.source === 'platform' || item.source === 'company')
      ? [[item.name, {scope: item.source, revision: Number(revision)}] as const] : [];
  }));
  const updates = new Map<string, CatalogSkill>();
  if (!pinned.size) return updates;
  const cacheKey = [...pinned.entries()]
    .map(([name, info]) => `${info.scope}:${name}@${info.revision}`)
    .sort()
    .join('|');
  if (!fresh) {
    const hit = updateCache.get(cacheKey);
    if (hit && Date.now() - hit.at < UPDATE_CACHE_TTL_MS) {
      updateCache.delete(cacheKey);
      updateCache.set(cacheKey, hit);
      return new Map(hit.updates);
    }
  }
  const gen = updateCacheGen;
  try {
    const response = await fetch(
      '/skills/catalog.json?names=' + encodeURIComponent([...pinned.keys()].join(',')),
      {credentials: 'same-origin'},
    );
    const value = response.ok ? await response.json() as {skills?: CatalogSkill[]} : null;
    for (const skill of value?.skills ?? []) {
      const selected = pinned.get(skill.name);
      if (selected && selected.scope === skill.scope && skill.revision > selected.revision) {
        updates.set(skill.name, skill);
      }
    }
    if (gen === updateCacheGen && response.ok && Array.isArray(value?.skills)) {
      if (updateCache.has(cacheKey)) updateCache.delete(cacheKey);
      updateCache.set(cacheKey, {updates: new Map(updates), at: Date.now()});
      while (updateCache.size > MAX_UPDATE_CACHE) {
        const oldest = updateCache.keys().next().value;
        if (oldest === undefined) break;
        updateCache.delete(oldest);
      }
    }
  } catch { /* The next read tries again. */ }
  return updates;
}

/* Owner decision: a selected Platform or Company skill whose exact revision no longer exists, for
 * example after a catalog sync, is selected again at its current revision, through the same owner-checked
 * action with `replace`. It is tried once per agent and skill in this page, so a skill the company no longer
 * offers is not asked again. This grants nothing: the content service checks each selection. */
async function repairSelections(local: SkillsLocal, bot: string, items: unknown[]): Promise<boolean> {
  const broken = items.filter((item): item is {name: string; source: string} => {
    const value = item as {name?: unknown; source?: unknown; unavailable?: unknown} | null;
    return !!value && value.unavailable === true && typeof value.name === 'string'
      && (value.source === 'platform' || value.source === 'company') && !local.repairTried.has(`${bot} ${value.name}`);
  });
  let repaired = false;
  for (const item of broken) {
    local.repairTried.add(`${bot} ${item.name}`);
    try {
      const {skill, refused} = await local.catalog.selectCatalogSkill(bot, item.name, undefined, true);
      if (skill && !refused) repaired = true;
    } catch { /* Tried again on the next page load. */ }
  }
  return repaired;
}

async function refreshSelectedSkills(
  ctx: ChatContext,
  local: SkillsLocal,
  attempt: number,
  bot: string,
  serial = local.skillRead,
  showFailure = false,
  fresh = false,
): Promise<void> {
  const {state} = ctx;
  const selection = ++local.selectedSkillRead;
  try {
    const items = await ctx.transport.request('bot_skills', {bot});
    if (isEpochActive(state.machine, attempt) && serial === local.skillRead && selection === local.selectedSkillRead
        && bot === currentBotId(state.machine)) {
      const list = Array.isArray(items) ? items as Skill[] : [];
      ctx.cache.patchBotSkills(bot, {selected: list, updatedAt: Date.now()});
      local.skillsView?.bot(bot, true, list);
      publishSkillCommands(local, {selected: list});
      if (await repairSelections(local, bot, list)) void refreshSelectedSkills(ctx, local, attempt, bot, serial, showFailure, true);
      else {
        const updates = await skillUpdates(list, fresh);
        if (isEpochActive(state.machine, attempt) && selection === local.selectedSkillRead && bot === currentBotId(state.machine)) {
          local.skillUpdateTargets = updates;
          local.skillsView?.updates([...updates.keys()]);
          // The agent's Skills tab button says how many skills have a newer revision.
          window.dispatchEvent(new CustomEvent('platform:skill-updates', {detail: {bot, count: updates.size}}));
        }
      }
    }
  } catch {
    if (showFailure && isEpochActive(state.machine, attempt) && serial === local.skillRead
        && selection === local.selectedSkillRead && bot === currentBotId(state.machine)) {
      local.skillsView?.bot(bot, true, []);
    }
  }
}

// ADR 0202: the owner's personal selections come from the selection store, not the computer.
// A failed read leaves the other rows and shows a small note.
async function refreshPersonalSelections(
  ctx: ChatContext,
  local: SkillsLocal,
  attempt: number,
  bot: string,
  serial: number,
): Promise<void> {
  const {state} = ctx;
  let items: unknown = null;
  let failed = false;
  try { items = await ctx.transport.request('bot_personal_skills', {bot}); } catch { items = null; failed = true; }
  if (!isEpochActive(state.machine, attempt) || serial !== local.skillRead || bot !== currentBotId(state.machine)) return;
  const list = Array.isArray(items) ? items as PersonalSelection[] : [];
  if (Array.isArray(items)) ctx.cache.patchBotSkills(bot, {personal: list, updatedAt: Date.now()});
  local.skillsView?.personal(bot, failed ? null : list, failed);
  publishSkillCommands(local, {personal: list});
}

function seedSkillsView(ctx: ChatContext, local: SkillsLocal, owner: string | null, bot: string, attached: Skill[] | null): void {
  const {state} = ctx;
  const botOwned = !!bot && state.knownBots.some(item => item.id === bot && !item.shared);
  const cachedBot = botOwned ? ctx.cache.getBotSkills(bot) : undefined;
  local.skillsView?.bot(bot, botOwned, botOwned ? (cachedBot?.selected ?? null) : null);
  local.skillsView?.personal(bot, botOwned ? (cachedBot?.personal ?? null) : null, false);
  window.dispatchEvent(new CustomEvent('platform:skill-updates', {detail: {bot, count: 0}}));
  local.skillsView?.assistant(state.knownBots.some(item => item.id === bot && !!item.kind));
  if (local.commandScope !== `${bot} ${owner || ''} ${botOwned}`) {
    local.commandScope = `${bot} ${owner || ''} ${botOwned}`;
    publishSkillCommands(local, {
      attached: attached ?? [],
      personal: botOwned ? (cachedBot?.personal ?? []) : [],
      selected: botOwned ? (cachedBot?.selected ?? []) : [],
      owned: botOwned && !!owner,
    });
  }
  if (owner) local.skillsView?.update(owner, attached);
}

async function refreshSkills(ctx: ChatContext, local: SkillsLocal, attempt: number): Promise<void> {
  const {state} = ctx;
  const owner = state.conversation;
  const serial = ++local.skillRead;
  const bot = currentBotId(state.machine) || '';
  const botOwned = !!bot && state.knownBots.some(item => item.id === bot && !item.shared);
  ++local.selectedSkillRead;
  const cachedConv = owner ? ctx.cache.getConversation(owner) : undefined;
  seedSkillsView(ctx, local, owner, bot, cachedConv?.attachedSkills ?? null);
  if (botOwned) void refreshSelectedSkills(ctx, local, attempt, bot, serial, true);
  const personalRead = botOwned ? refreshPersonalSelections(ctx, local, attempt, bot, serial) : null;
  local.skillsView?.company([]);
  try {
    const items = await ctx.transport.request('skills', {conversation: owner});
    if (!isEpochActive(state.machine, attempt) || serial !== local.skillRead || !Array.isArray(items)) return;
    if (owner) ctx.cache.patchConversation(owner, {attachedSkills: items as Skill[]});
    local.skillsView?.update(owner!, items as Skill[]);
    publishSkillCommands(local, {attached: items as Skill[]});
  } catch {
    if (isEpochActive(state.machine, attempt) && serial === local.skillRead) {
      local.skillsView?.update(owner!, null, 'Skills are temporarily unavailable. Reconnecting…');
    }
  }
  if (personalRead) await personalRead;
}

async function updateOneSkill(local: SkillsLocal, bot: string, name: string): Promise<string> {
  const target = local.skillUpdateTargets.get(name);
  return (await local.catalog.selectCatalogSkill(bot, name, target ? [target] : undefined, true)).refused;
}

/* Update all moves each Company selection with a newer revision through the same owner-checked
 * action as one Update, one skill at a time, and reads the list once at the end. */
async function updateAllSkills(ctx: ChatContext, local: SkillsLocal, bot: string): Promise<string[]> {
  const {state} = ctx;
  const refused: string[] = [];
  for (const name of [...local.skillUpdateTargets.keys()]) {
    if (state.machine.stopped || bot !== currentBotId(state.machine)) break;
    try {
      const reason = await updateOneSkill(local, bot, name);
      if (reason) refused.push(name);
    } catch {
      refused.push(name);
    }
  }
  void refreshSelectedSkills(ctx, local, state.machine.epoch, bot, local.skillRead, true, true);
  return refused;
}

function mountSkillsPanel(ctx: ChatContext, local: SkillsLocal): SkillsViewHandle | null {
  const {page, state} = ctx;
  if (!page.skills) return null;

  // After a personal selection changes in the drawer, wait for the refreshed
  // personal selection list before the toggle releases its busy state.
  const refreshAfter = async <T>(change: Promise<T>) => {
    const attempt = state.machine.epoch;
    const value = await change;
    if (isEpochActive(state.machine, attempt)) await refreshSkills(ctx, local, attempt);
    return value;
  };

  return mountSkills(page.skills, {
    remind: async (owner: string, name: string) => {
      if (state.machine.stopped || owner !== state.conversation) throw new Error('Conversation changed.');
      await ctx.transport.request('skill_remind', {conversation: owner, request: crypto.randomUUID(), name});
    },
    detach: async (owner: string, name: string, source = '') => {
      if (state.machine.stopped || owner !== state.conversation) throw new Error('Conversation changed.');
      const attempt = state.machine.epoch;
      // ADR 0202 note 2026-10-21: a personal skill that a skill command attached has its own action.
      await ctx.transport.request(source === 'personal' ? 'skill_personal_detach' : 'skill_detach', {conversation: owner, name});
      if (isEpochActive(state.machine, attempt)) await refreshSkills(ctx, local, attempt);
    },
    selectForBot: async (bot: string, owner: string, name: string) => {
      if (state.machine.stopped || owner !== state.conversation || bot !== currentBotId(state.machine)) throw new Error('Conversation changed.');
      const attempt = state.machine.epoch;
      const result = await ctx.transport.request<{refused?: string}>('bot_skill_select', {bot, conversation: owner, name});
      if (isEpochActive(state.machine, attempt)) await refreshSkills(ctx, local, attempt);
      return result;
    },
    removeFromBot: async (bot: string, name: string, source: string) => {
      if (state.machine.stopped || bot !== currentBotId(state.machine)) throw new Error('Agent changed.');
      const attempt = state.machine.epoch;
      // ADR 0202: a personal row removes the selection only; the file stays on the computer.
      if (source === 'personal') await ctx.transport.request('bot_personal_remove', {bot, name});
      else {
        await ctx.transport.request(
          source === 'platform' || source === 'company' ? 'bot_skill_catalog_remove' : 'bot_skill_remove',
          {bot, name},
        );
      }
      if (isEpochActive(state.machine, attempt)) await refreshSkills(ctx, local, attempt);
    },
    // ADR 0269: the switch uses the owner-checked action of /skills add.
    catalog: (query: string) => local.catalog.catalogSkills(query, true),
    publicSkills: async (query: string) => {
      const response = await fetch('/skills/public.json?q=' + encodeURIComponent(query), {credentials: 'same-origin'});
      const value = response.ok ? await response.json().catch(() => null) : null;
      if (!Array.isArray(value?.skills)) throw new Error('Public skills are unavailable.');
      return value as PublicSearch;
    },
    installPublic: async (bot: string, identifier: string) => {
      const owner = await ctx.transport.request('ensure', {bot});
      if (typeof owner !== 'string' || !owner) throw new Error('Invalid conversation.');
      // Never replay this mutation, including after a refused or lost reply.
      await ctx.transport.request('skill_install_request', {conversation: owner, request: crypto.randomUUID(), identifier}, false);
    },
    skillText: (scope, name, revision) => readCatalogSkillText(scope as SkillScope, name, revision),
    addToBot: async (bot: string, name: string) => {
      if (state.machine.stopped || bot !== currentBotId(state.machine)) throw new Error('Agent changed.');
      const attempt = state.machine.epoch;
      const {refused} = await local.catalog.selectCatalogSkill(bot, name);
      if (isEpochActive(state.machine, attempt)) await refreshSkills(ctx, local, attempt);
      return refused ? {refused} : {};
    },
    updateSkill: async (bot: string, name: string) => {
      const refused = await updateOneSkill(local, bot, name);
      if (refused) throw new Error(refused);
      void refreshSelectedSkills(ctx, local, state.machine.epoch, bot, local.skillRead, true, true);
    },
    updateAllSkills: (bot: string) => updateAllSkills(ctx, local, bot),
    catalogSkillsOf: (bot: string) => state.knownBots.find(item => item.id === bot)?.catalog_skills === true,
    setCatalogSkills: async (bot: string, on: boolean) => {
      if (state.machine.stopped || bot !== currentBotId(state.machine)) throw new Error('Agent changed.');
      await ctx.transport.request('bot_catalog_skills', {bot, on});
      await ctx.ops.refreshBots();
    },
    // ADR 0202: the bot owner's personal selections; the content service checks the owner.
    personal: {
      list: (bot: string) => ctx.transport.request<PersonalSelection[]>('bot_personal_skills', {bot}),
      select: (bot: string, name: string, description: string) =>
        refreshAfter(ctx.transport.request<{refused?: string}>('bot_personal_select', {bot, name, description: description.slice(0, 1024)})),
      remove: async (bot: string, name: string) => { await refreshAfter(ctx.transport.request('bot_personal_remove', {bot, name})); },
      forget: async (name: string) => { await refreshAfter(ctx.transport.request('personal_skill_forget', {name})); },
      botName: (bot: string) => state.knownBots.find(item => item.id === bot)?.name || 'this agent',
    },
  });
}

export function createSkillsController(ctx: ChatContext) {
  const {state} = ctx;
  const catalog = createCatalogSkills(ctx);
  const local: SkillsLocal = {
    catalog,
    skillsView: null,
    skillRead: 0,
    selectedSkillRead: 0,
    // ADR 0202 note 2026-10-21: skill commands come from the same three reads as the Skills tab,
    // in its order: conversation attachments, personal selections, then catalog selections.
    // ADR 0202 note 2026-10-21 (all personal skills): with the member's own bot, every other
    // personal skill from the last skills list of this page session also has a command, after
    // the others. Its command first attaches the skill to this conversation. With a shared bot,
    // or before any list answered, only the skills above have commands.
    commandScope: '',
    commandSkills: {attached: [], personal: [], selected: [], owned: false},
    skillUpdateTargets: new Map(),
    repairTried: new Set(),
  };

  local.skillsView = mountSkillsPanel(ctx, local);

  subscribePersonalSkills(() => { if (!state.machine.stopped) publishSkillCommands(local, {}); });

  // The attach of a skill command: the content service checks the conversation and the bot owner.
  setSkillAttacher(async (name: string) => {
    const owner = state.conversation;
    const bot = currentBotId(state.machine);
    const attempt = state.machine.epoch;
    if (state.machine.stopped || !owner || !bot || !state.knownBots.some(item => item.id === bot && !item.shared)) {
      throw new CommandRefused('Your skills can be attached only in a conversation with your own agent.');
    }
    const skill = (knownPersonalSkills() || []).find(item => item.name === name);
    const result = await ctx.transport.request('skill_personal_attach', {
      conversation: owner,
      name,
      description: (skill?.description || '').slice(0, 1024),
    }) as {refused?: string} | null;
    // Another page may have attached it already; the command then only sends the message.
    if (typeof result?.refused === 'string' && result.refused !== 'That skill is already attached to this conversation.') {
      throw new CommandRefused(`${result.refused} Nothing was sent.`);
    }
    if (!isEpochActive(state.machine, attempt) || owner !== state.conversation) {
      throw new CommandRefused('The conversation changed. Nothing was sent.');
    }
    void refreshSkills(ctx, local, attempt);
  });

  return {
    skillsView: local.skillsView,
    seedSkillsFromCache: (owner: string, botId: string | null, attached: Skill[] | null) =>
      seedSkillsView(ctx, local, owner, botId || '', attached),
    refreshSkills: (attempt: number) => refreshSkills(ctx, local, attempt),
    refreshSelectedSkills: (attempt: number, bot: string, serial?: number, showFailure?: boolean, fresh?: boolean) =>
      refreshSelectedSkills(ctx, local, attempt, bot, serial, showFailure, fresh),
    catalogSkills: catalog.catalogSkills,
    selectCatalogSkill: catalog.selectCatalogSkill,
    templateSkillsReady: catalog.templateSkillsReady,
    applyTemplateSkills: catalog.applyTemplateSkills,
  };
}
