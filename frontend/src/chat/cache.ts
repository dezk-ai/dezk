/* Bounded in-memory LRU cache for instant agent conversation switching (stale-while-revalidate).
 * Holds no persistent storage and is cleared completely on sign-out and pagehide. */
import type {Page, PageHistory, Turn} from '../history';
import type {PersonalSelection} from '../personal-skills';
import type {Routine} from '../routine-types';
import type {Skill} from '../skills';

const MAX_CONVERSATIONS = 16;
const MAX_BOT_SKILLS = 16;
const MAX_BOT_CONVERSATIONS = 32;

export const PREFETCH_FRESH_MS = 15_000;

export type BotLookup = {
  bot?: string | null;
  id?: string | null;
  name: string;
  computer_on_demand?: boolean;
};

export type CachedBotMeta = {
  bot: string | null;
  name: string;
  computerOnDemand: boolean;
};

export type CachedConversation = {
  pages: PageHistory;
  turns: Turn[];
  resumeToken: string;
  botMeta: CachedBotMeta | null;
  schedules: Routine[] | null;
  attachedSkills: Skill[] | null;
  updatedAt: number;
};

export type CachedBotSkills = {
  selected: Skill[] | null;
  personal: PersonalSelection[] | null;
  updatedAt: number;
};

function lruGet<K, V>(map: Map<K, V>, key: K): V | undefined {
  const value = map.get(key);
  if (value === undefined) return undefined;
  map.delete(key);
  map.set(key, value);
  return value;
}

function lruSet<K, V>(map: Map<K, V>, key: K, value: V, max: number): void {
  if (map.has(key)) map.delete(key);
  map.set(key, value);
  while (map.size > max) {
    const oldest = map.keys().next().value;
    if (oldest === undefined) break;
    map.delete(oldest);
  }
}

export type ChatCache = {
  getConversation: (id: string) => CachedConversation | undefined;
  setConversation: (id: string, entry: CachedConversation) => void;
  patchConversation: (id: string, patch: Partial<CachedConversation>) => void;
  deleteConversation: (id: string) => void;
  getBotSkills: (bot: string) => CachedBotSkills | undefined;
  patchBotSkills: (bot: string, patch: Partial<CachedBotSkills>) => void;
  deleteBotSkills: (bot: string) => void;
  getBotConversation: (bot: string) => string | null;
  getBotConversationRev: (bot: string) => number;
  setBotConversation: (bot: string, conversation: string) => void;
  seedBotConversation: (bot: string, conversation: string) => void;
  deleteBotConversation: (bot: string) => void;
  getPrefetch: (conversation: string) => Promise<Page> | undefined;
  setPrefetch: (conversation: string, promise: Promise<Page>) => void;
  deletePrefetch: (conversation: string) => void;
  getResumePrefetch: (conversation: string) => string;
  setResumePrefetch: (conversation: string, token: string) => void;
  deleteResumePrefetch: (conversation: string) => void;
  getBotMetaPrefetch: (conversation: string) => Promise<BotLookup | null> | undefined;
  setBotMetaPrefetch: (conversation: string, promise: Promise<BotLookup | null>) => void;
  deleteBotMetaPrefetch: (conversation: string) => void;
  clear: () => void;
};

export function createChatCache(): ChatCache {
  const conversations = new Map<string, CachedConversation>();
  const botSkills = new Map<string, CachedBotSkills>();
  const botConversation = new Map<string, string>();
  const botConversationRev = new Map<string, number>();
  const bumpBotRev = (bot: string) => { botConversationRev.set(bot, (botConversationRev.get(bot) ?? 0) + 1); };
  const prefetchInFlight = new Map<string, Promise<Page>>();
  const resumePrefetch = new Map<string, string>();
  const botMetaPrefetch = new Map<string, Promise<BotLookup | null>>();

  return {
    getConversation: id => lruGet(conversations, id),
    setConversation: (id, entry) => lruSet(conversations, id, entry, MAX_CONVERSATIONS),
    patchConversation: (id, patch) => {
      const existing = conversations.get(id);
      if (!existing) return;
      lruSet(conversations, id, {...existing, ...patch}, MAX_CONVERSATIONS);
    },
    deleteConversation: id => {
      conversations.delete(id);
      prefetchInFlight.delete(id);
      resumePrefetch.delete(id);
      botMetaPrefetch.delete(id);
    },
    getBotSkills: bot => lruGet(botSkills, bot),
    patchBotSkills: (bot, patch) => {
      const existing = botSkills.get(bot) ?? {selected: null, personal: null, updatedAt: 0};
      lruSet(botSkills, bot, {...existing, ...patch}, MAX_BOT_SKILLS);
    },
    deleteBotSkills: bot => { botSkills.delete(bot); },
    getBotConversation: bot => lruGet(botConversation, bot) ?? null,
    getBotConversationRev: bot => botConversationRev.get(bot) ?? 0,
    setBotConversation: (bot, conversation) => {
      if (botConversation.get(bot) !== conversation) bumpBotRev(bot);
      lruSet(botConversation, bot, conversation, MAX_BOT_CONVERSATIONS);
    },
    seedBotConversation: (bot, conversation) => {
      lruSet(botConversation, bot, conversation, MAX_BOT_CONVERSATIONS);
    },
    deleteBotConversation: bot => { bumpBotRev(bot); botConversation.delete(bot); },
    getPrefetch: conversation => prefetchInFlight.get(conversation),
    setPrefetch: (conversation, promise) => { prefetchInFlight.set(conversation, promise); },
    deletePrefetch: conversation => { prefetchInFlight.delete(conversation); },
    getResumePrefetch: conversation => resumePrefetch.get(conversation) ?? '',
    setResumePrefetch: (conversation, token) => { if (token) resumePrefetch.set(conversation, token); },
    deleteResumePrefetch: conversation => { resumePrefetch.delete(conversation); },
    getBotMetaPrefetch: conversation => botMetaPrefetch.get(conversation),
    setBotMetaPrefetch: (conversation, promise) => { botMetaPrefetch.set(conversation, promise); },
    deleteBotMetaPrefetch: conversation => { botMetaPrefetch.delete(conversation); },
    clear: () => {
      conversations.clear();
      botSkills.clear();
      botConversation.clear();
      botConversationRev.clear();
      prefetchInFlight.clear();
      resumePrefetch.clear();
      botMetaPrefetch.clear();
    },
  };
}
