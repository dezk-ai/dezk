/* Skills Hub catalog lookup, owner-checked catalog selection, and one-time template skill setup. */
import {TEMPLATES, templateInstructions, templateSkills} from '../bot-presets';
import {CommandRefused} from '../chat-commands';
import {post} from '../client';
import {currentBotId} from './machine';
import type {CatalogSkill, ChatContext} from './types';

// How long this page keeps asking for a template skill the catalog does not offer yet.
const TEMPLATE_WAIT_MS = 10 * 60 * 1000;
// A first message waits this long for the agent's template skills, so the turn can read them.
// The content service can take 50 seconds to offer a just-published revision, so the wait outlasts that,
// and the page asks often while a message can be waiting.
const TEMPLATE_SEND_WAIT_MS = 60_000;
const TEMPLATE_RETRY_SOON_MS = 5_000;
const TEMPLATE_RETRY_MS = 30_000;
const BROWSE_CACHE_TTL_MS = 30_000;
const MAX_BROWSE_CACHE = 32;

const browseCache = new Map<string, {skills: CatalogSkill[]; at: number}>();
const browseInFlight = new Map<string, Promise<CatalogSkill[]>>();
let browseCacheGen = 0;

function clearBrowseCache() {
  browseCacheGen++;
  browseCache.clear();
  browseInFlight.clear();
}

if (typeof window !== 'undefined') {
  window.addEventListener('platform-signed-out', clearBrowseCache);
  window.addEventListener('pagehide', clearBrowseCache);
}

export function createCatalogSkills(ctx: ChatContext) {
  const {page, state, status} = ctx;

  // An internal issue, as Hermes `/skills search|install|uninstall`: the Skills Hub list for search and names,
  // the owner-checked chat actions for the change. A personal or hub skill stays in the Skills tab.
  async function catalogSkills(query: string, browse = false, fresh = false): Promise<CatalogSkill[]> {
    if (browse && !fresh) {
      const hit = browseCache.get(query);
      if (hit && Date.now() - hit.at < BROWSE_CACHE_TTL_MS) {
        browseCache.delete(query);
        browseCache.set(query, hit);
        return hit.skills;
      }
      const existing = browseInFlight.get(query);
      if (existing) return existing;
    }
    const gen = browseCacheGen;
    const flight = (async () => {
      const response = await fetch(
        '/skills/catalog.json?q=' + encodeURIComponent(query) + (browse ? '&browse=1' : ''),
        {credentials: 'same-origin'},
      );
      const value = response.ok ? await response.json().catch(() => null) : null;
      if (!Array.isArray(value?.skills)) throw new CommandRefused('Skills Hub is unavailable. Try again later.');
      const skills = value.skills as CatalogSkill[];
      if (browse && gen === browseCacheGen) {
        if (browseCache.has(query)) browseCache.delete(query);
        browseCache.set(query, {skills, at: Date.now()});
        while (browseCache.size > MAX_BROWSE_CACHE) {
          const oldest = browseCache.keys().next().value;
          if (oldest === undefined) break;
          browseCache.delete(oldest);
        }
      }
      return skills;
    })().finally(() => {
      if (browse && browseInFlight.get(query) === flight) browseInFlight.delete(query);
    });
    if (browse && !fresh) browseInFlight.set(query, flight);
    return flight;
  }

  /* One skill from the Skills Hub list for this agent, through the owner-checked chat action that /skills add uses.
   * A company copy comes before the platform one. Returns false when the member may not select it. */
  async function selectCatalogSkill(bot: string, name: string, found?: CatalogSkill[], replace = false) {
    const matches = (found ?? await catalogSkills(name)).filter(skill => skill.name === name);
    let skill = matches.find(item => item.scope === 'company') || matches[0];
    if (!skill) return {skill: null, refused: `No Platform or Company skill is called ${name}.`};
    /* ADR 0247: a hub skill that this install lacks is copied here first, so the selection below stays the same. */
    if (skill.hub) {
      const copied = await post<{skill?: CatalogSkill; refused?: string}>('/skills/hub-copy', page.csrf, {body: {name}})
        .catch(() => ({refused: "That skill isn't available right now. Try again later."}) as {skill?: CatalogSkill; refused?: string});
      if (!copied.skill) return {skill: null, refused: copied.refused || `${name} is not available.`};
      skill = copied.skill;
    }
    const result = await ctx.transport.request('bot_skill_catalog_select', {
      bot,
      scope: skill.scope,
      catalog_id: skill.id,
      revision: skill.revision,
      ...(replace ? {replace: true} : {}),
    }) as {refused?: string} | null;
    return {skill, refused: typeof result?.refused === 'string' ? result.refused : ''};
  }

  /* Owner decision, option A: the member's own agent whose instructions still equal a template's gets
   * each listed skill the member may select, once per agent, through the same owner-checked action. The page
   * records the agent when it is done, so a skill the member removes later stays removed. A new agent made from a
   * template is matched the same way when the list is read after it is added. A transport failure records nothing,
   * so the next page load tries again. This grants nothing: the content service checks every selection. */
  let templateDone = new Set(page.templateSkills?.done ?? []);
  let templateRun = false;
  let templateStopped = false;
  const templateFirst = new Map<string, number>();

  function templateSelecting() {
    const bot = state.knownBots.find(item => item.id === currentBotId(state.machine));
    // A new agent counts before its first selection starts, because the list read that starts it can come later.
    return !templateStopped && !!page.templateSkills?.url && !!bot && !bot.shared && !bot.kind && !templateDone.has(bot.id)
      && TEMPLATES.some(item => templateInstructions(item) === bot.instructions);
  }

  async function templateSkillsReady() {
    // A message can go out before the list that names a new agent is read.
    if (!state.knownBots.some(item => item.id === currentBotId(state.machine))) await ctx.ops.refreshBots();
    if (!templateSelecting()) return;
    status('Setting up this agent’s skills…');
    const end = Date.now() + TEMPLATE_SEND_WAIT_MS;
    while (!state.machine.stopped && templateSelecting() && Date.now() < end) {
      await new Promise(resolve => setTimeout(resolve, 250));
    }
    status('');
  }

  async function applyTemplateSkills() {
    const url = page.templateSkills?.url;
    if (!url || templateRun || state.machine.stopped) return;
    const due = state.knownBots.flatMap(bot => {
      if (bot.shared || bot.kind || templateDone.has(bot.id)) return [];
      const template = TEMPLATES.find(item => templateInstructions(item) === bot.instructions);
      return template ? [{bot, template}] : [];
    });
    if (!due.length) return;
    templateRun = true;
    const finished: string[] = [];
    let retryLater = false;
    let retrySoon = false;
    try {
      for (const {bot, template} of due) {
        // A skill the catalog does not offer yet (a just-published revision the content service has not
        // read) stays due for a while, and the agent is not recorded, so a later read of the list selects it.
        // A selected skill and a lasting refusal (the agent is full) count as done; so does a skill still missing
        // after the wait, because a company may never offer it.
        let waiting = false;
        const names = templateSkills(template);
        let batch: CatalogSkill[] | undefined;
        if (names.length > 1) {
          try {
            const response = await fetch(
              '/skills/catalog.json?names=' + encodeURIComponent(names.join(',')),
              {credentials: 'same-origin'},
            );
            const value = response.ok ? await response.json().catch(() => null) : null;
            if (Array.isArray(value?.skills)) batch = value.skills as CatalogSkill[];
          } catch { /* fall back per skill below */ }
        }
        for (const name of names) {
          const matched = batch?.filter(skill => skill.name === name);
          const {skill, refused} = await selectCatalogSkill(bot.id, name, matched?.length ? matched : undefined);
          if (!skill || (refused && !/already selected|at most/.test(refused))) waiting = true;
        }
        const first = templateFirst.get(bot.id) ?? Date.now();
        templateFirst.set(bot.id, first);
        if (waiting && Date.now() - first < TEMPLATE_WAIT_MS) {
          retryLater = true;
          retrySoon ||= Date.now() - first < TEMPLATE_SEND_WAIT_MS;
          if (bot.id === currentBotId(state.machine) && !state.machine.stopped) void ctx.ops.refreshSkills(state.machine.epoch);
          continue;
        }
        finished.push(bot.id);
        templateDone.add(bot.id);
        if (bot.id === currentBotId(state.machine) && !state.machine.stopped) void ctx.ops.refreshSkills(state.machine.epoch);
      }
    } catch {
      // Stop at a failed read or selection; what finished is still recorded.
      templateStopped = true;
    } finally {
      templateRun = false;
      if (retryLater && !state.machine.stopped) {
        setTimeout(() => void applyTemplateSkills(), retrySoon ? TEMPLATE_RETRY_SOON_MS : TEMPLATE_RETRY_MS);
      }
    }
    if (!finished.length) return;
    finished.forEach(id => templateDone.add(id));
    try {
      const response = await fetch(url, {
        method: 'POST',
        credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': page.csrf},
        body: JSON.stringify({done: finished}),
      });
      const value = response.ok && !response.redirected ? await response.json() : null;
      if (Array.isArray(value?.done)) templateDone = new Set(value.done);
    } catch {
      // Not recorded: the next page load selects again, and a selected skill stays selected.
    }
  }

  return {catalogSkills, selectCatalogSkill, templateSkillsReady, applyTemplateSkills};
}
