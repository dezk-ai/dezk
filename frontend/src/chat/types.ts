/* Shared types, constants, pure helpers, and scoped browser storage for the chat controller. */
import type {Bot, mountBots} from '../bots';
import type {mount} from '../chat-mount';
import type {ClientError} from '../client';
import type {mountComposer} from '../composer';
import type {Page, PageHistory, Turn} from '../history';
import type {mountJobs} from '../jobs';
import type {mountRoutines} from '../routines';
import {parseRoute} from '../route';
import type {mountSkills, Skill} from '../skills';
import {useSlot} from '../slots';
import type {typingStart} from '../typing-start';
import type {BotLookup, ChatCache} from './cache';
import {
  chatMachineReducer,
  createChatMachineState,
  type ChatMachineEvent,
  type ChatMachineState,
} from './machine';

/** The chat edge reads that the page's reader offers in every edition (ADR 0178, 0228). `run_usage` gives the open
 * per-turn token and cost line. docs/editions.md (amendment of 2026-11-26): an extension's `page.read` entries add their own
 * `actions` and the `retried` reads that a fresh enrollment can refuse once. */
export const OPEN_READS: readonly string[] = [
  'activity_state', 'activity_ack', 'activity_stop',
  'room_reviews', 'shown_versions', 'conversation_files', 'run_usage',
];

export const pageReads = (field: 'actions' | 'retried') =>
  useSlot('page.read').flatMap(
    entry => (entry.data as Partial<Record<typeof field, readonly string[]>> | undefined)?.[field] ?? [],
  );

export type ChatPage = {
  /** The conversation list's container. */
  history: HTMLElement;
  /** The composer's container. */
  composer: HTMLElement;
  /** The routines panel, when the page has one. */
  schedules?: HTMLElement | null;
  /** The agent's background jobs, above its routines, when the page has them. */
  jobs?: HTMLElement | null;
  /** The conversation skills drawer's container, when the page has one. */
  skills?: HTMLElement | null;
  /** Opens skill management from the bot context panel. */
  openSkills?: () => void;
  /** Opens Manage computer in the Computer panel, where the member restarts the computer. */
  openComputers?: () => void;
  openModelKeys?: () => void;
  /** The bots section, shown once the bots are read unless it is a drawer. */
  botsSection?: HTMLElement | null;
  /** ADR 0209 phase 2: the shell offers the assistant bots (ASSISTANT_BOTS_ENABLED and a qualifying member).
   * Without it the page lists no assistant bot and relays no call. */
  assistantBots?: boolean;
  /** The member's own bots whose template skills were already selected, and where to add more. */
  computerSetup?: {size: string; setup_url: string | null};
  templateSkills?: {done: readonly string[]; url: string};
  // Whether the page still makes this new member's "Getting Started" agent, and where it claims it.
  gettingStarted?: {due: boolean; url: string};
  /** The Django CSRF token the chat edge's authorization call takes. */
  csrf: string;
  status: (text: string) => void;
  failure: (message: string) => void;
  clearFailure: () => void;
  /** The open conversation's bot name, or null to hide the line. */
  botLine: (name: string | null) => void;
  /** The desktop caption for the open conversation's bot. */
  caption: (text: string) => void;
  /** The shareable link for the open conversation. */
  conversationLink: (id: string) => void;
};

export type Pending = {
  conversation: string;
  request: string;
  text: string;
  attachments?: string[];
  spoken?: true;
};

export type Recent = {
  conversation: string;
  bot: string | null;
  turns: number;
  updated: number | null;
  title: string;
  renamed?: boolean;
};

export type Active = {bot: string | null; conversation: string};

// ADR 0178: the room and activity panes' subscriptions, carried by the window's one stream.
export type WindowSubscription = {
  subscription: object;
  data: (value: unknown) => void;
  end: (error?: Error) => void;
};

export type CatalogSkill = {
  scope: 'platform' | 'company';
  id: string;
  revision: number;
  hub?: boolean;
  name: string;
  description: string;
};

export type ChatHeader = {name: string | null; caption: string};

export type OpenRetryResult = 'opened' | 'missing' | 'stopped' | ClientError;

export type ComposerHandle = ReturnType<typeof mountComposer>;
export type HistoryViewHandle = ReturnType<typeof mount>;
export type JobsViewHandle = ReturnType<typeof mountJobs>;
export type RoutinesViewHandle = ReturnType<typeof mountRoutines>;
export type SkillsViewHandle = ReturnType<typeof mountSkills>;
export type BotsViewHandle = ReturnType<typeof mountBots>;
export type ComputerStartHandle = ReturnType<typeof typingStart>;

export const uuid = (value: unknown): value is string =>
  typeof value === 'string' && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(value);

const SCOPE = /^[0-9a-f]{24}$/;

// A saved conversation the host keeps answering "not found" for this long,
// across reloads, is dropped. Not sooner: a restarted host refuses reads while
// it publishes the login again (about six seconds, 2026-09-20).
export const MISSING_GRACE_MS = 60_000;
export const SENT_HOLD_MS = 60_000;

export const linkedConversation = () => parseRoute(location.hash).conversation;

export const DEAD_BOT_NOTICE =
  'The agent for that conversation is no longer available; your latest conversation was opened.';
export const NO_LIVE_BOT =
  'All your agents are suspended, so no other conversation was opened. Your saved history is retained. Ask your company administrator to resume an agent.';
export const OPEN_FAILED =
  'Your latest conversation could not be opened. Choose an agent from the sidebar, or reload this page to try again.';
export const UNAVAILABLE_BOT_MESSAGE =
  'This agent is unavailable. Choose an agent from the sidebar to continue. Your saved history is retained.';

/** What a failed chat request means for the member: a passing fault, ended access or a refusal. */
export function chatFailure(status?: number): string {
  const retained = 'Your saved history is retained.';
  if (status === undefined || status >= 500) return `Chat could not reach the service. Try again in a moment. ${retained}`;
  if (status === 403 || status === 404) return `You no longer have access to this chat. ${retained}`;
  return `This request could not be completed. Try again; if it repeats, tell your company administrator. ${retained}`;
}

// A room (ADR 0133) or the Admin assistant (ADR 0155) drawn over the chat owns the header until it closes.
// An assistant that an extension adds to the rail sets its own class.
export const roomOpen = () =>
  document.body.classList.contains('room-open') || document.body.classList.contains('assistant-open');

export const extensionAssistantOpen = () =>
  document.body.classList.contains('extension-assistant-open');

export const botNamesOf = (bots: Bot[]) =>
  Object.fromEntries(bots.filter(bot => bot.bot_version).map(bot => [bot.bot_version!, bot.name]));

export const outcomes = (turns: {message?: unknown; outcome?: unknown}[] | null) =>
  (turns || []).map(turn => `${turn.message}:${turn.outcome}`).join('|');

/* The turn that a Stop in the composer ends: the newest one that still runs. */
export function runningOf(turns: Turn[]) {
  return [...turns].reverse().find(
    turn => ['queued', 'admitted', 'canceling'].includes(turn.state as string)
      && turn.outcome === 'incomplete' && uuid(turn.run),
  );
}

// The reason for each move the member did not ask for, for the browser console.
export const noteMove = (reason: string, from: string | null, to: string) =>
  console.info('[chat] conversation moved', reason, from, to);

// ADR 0305: each draft keeps whether dictation wrote it, so the mark returns with the text.
// An unconfirmed send also keeps its client request UUID so a reload neither double-sends nor loses it.
export type Draft = {text: string; spoken: boolean; request?: string};

export type ChatState = {
  selectedBot: string;
  token: string;
  conversation: string | null;
  pending: Pending | null;
  pendingFilesKey: string;
  stream: AbortController | null;
  machine: ChatMachineState;
  dispatch: (event: ChatMachineEvent) => ChatMachineState;
  windowSubscriptions: Map<string, WindowSubscription>;
  lastStreamByteAt: number;
  lastHistoryAt: number;
  // The edge's proof of the state this page last read in full; a
  // reconnect that sends it skips the history read while nothing changed.
  resumeToken: string;
  knownBots: Bot[];
  botsLoaded: boolean;
  header: ChatHeader;
  lastWarmup: number;
  pages: PageHistory | null;
  lastTurns: Turn[];
  railRunning: boolean;
  // The conversation pointers this browser keeps are filed under the signed-in
  // membership's opaque scope from /chat/authorize.
  scope: string;
  // Way out of waiting for the current foreground admission after switching conversations.
  leaveSubmission: () => void;
  retried: string[] | undefined;
  // The conversation this page last wrote into the URL itself: its hashchange
  // is not a link the person followed.
  routed: string | null;
  // Schedules change with a turn's outcome, not with each streamed chunk.
  scheduleSignature: string;
  // The server's current context for each bot, including a newly reset empty one.
  // Null until the first list answers: the page cannot tell "none" from "not yet".
  recent: Recent[] | null;
  lastSentAt: number;
};

export function createChatState(): ChatState {
  const now = Date.now();
  const state: ChatState = {
    selectedBot: '',
    token: '',
    conversation: null,
    pending: null,
    pendingFilesKey: '',
    stream: null,
    machine: createChatMachineState(),
    dispatch(event: ChatMachineEvent) {
      state.machine = chatMachineReducer(state.machine, event);
      return state.machine;
    },
    windowSubscriptions: new Map(),
    lastStreamByteAt: now,
    lastHistoryAt: now,
    resumeToken: '',
    knownBots: [],
    botsLoaded: false,
    header: {name: null, caption: 'Cloud computer'},
    lastWarmup: -Infinity,
    pages: null,
    lastTurns: [],
    railRunning: false,
    scope: '',
    leaveSubmission: () => {},
    retried: undefined,
    routed: null,
    scheduleSignature: '',
    recent: null,
    lastSentAt: 0,
  };
  return state;
}

export type ChatStorage = {
  adoptScope: (value: unknown) => void;
  remember: (key: string, value: string) => void;
  recall: (key: string) => string | null;
  forget: (key: string) => void;
  noteTab: (key: string, value: string) => void;
  tabNote: (key: string) => string | null;
  draft: (conversation: string) => Draft | undefined;
  keepDraft: (conversation: string, draft: Draft) => void;
  clearSentDraft: (conversation: string, text: string, draftText?: string) => void;
  dropDrafts: () => void;
  missingLongEnough: (id: string) => boolean;
};

export function createChatStorage(state: ChatState): ChatStorage {
  const KEY_PREFIX = 'ap.';
  const storageKey = (key: string) => KEY_PREFIX + (state.scope ? state.scope + '.' : '') + key;
  const remember = (key: string, value: string) => { try { localStorage.setItem(storageKey(key), value); } catch {} };
  const recall = (key: string) => { try { return localStorage.getItem(storageKey(key)); } catch { return null; } };
  const forget = (key: string) => { try { localStorage.removeItem(storageKey(key)); } catch {} };
  // Whether the address names a link the person followed or a
  // conversation this tab opened itself is kept for the tab, so a reload gives
  // the same answer. The browser's navigation type called a reload of a
  // followed link a reload, and the page moved away from it.
  const noteTab = (key: string, value: string) => { try { sessionStorage.setItem(storageKey(key), value); } catch {} };
  const tabNote = (key: string) => { try { return sessionStorage.getItem(storageKey(key)); } catch { return null; } };

  // ADR 0106 (amendment of 2026-12-28, Proposed): unsent text stays in this tab, under the membership scope. Without a
  // scope the page cannot tell whose text it is, so only the page's memory keeps it.
  const drafts = new Map<string, Draft>();
  const removeDrafts = (keep: string | null) => {
    const kept = keep ? `${KEY_PREFIX}${keep}.` : '';
    try {
      for (const key of Object.keys(sessionStorage)) {
        if (!key.startsWith(KEY_PREFIX) || (kept && key.startsWith(kept))) continue;
        const rest = key.slice(KEY_PREFIX.length);
        const dot = rest.indexOf('.');
        if (dot > 0 && SCOPE.test(rest.slice(0, dot)) && rest.slice(dot + 1).startsWith('draft.'))
          sessionStorage.removeItem(key);
      }
    } catch {}
  };
  function draft(conversation: string): Draft | undefined {
    const held = drafts.get(conversation);
    if (held || !state.scope) return held;
    try {
      const saved = JSON.parse(tabNote('draft.' + conversation) || 'null');
      if (!saved || typeof saved.text !== 'string') return undefined;
      return {
        text: saved.text,
        spoken: saved.spoken === true,
        ...(uuid(saved.request) ? {request: saved.request} : {}),
      };
    } catch { return undefined; }
  }
  function keepDraft(conversation: string, value: Draft) {
    const stored: Draft = value.request && uuid(value.request)
      ? {text: value.text, spoken: value.spoken, request: value.request}
      : {text: value.text, spoken: value.spoken};
    if (stored.text) drafts.set(conversation, stored); else drafts.delete(conversation);
    if (!state.scope) return;
    if (stored.text) noteTab('draft.' + conversation, JSON.stringify(stored));
    else try { sessionStorage.removeItem(storageKey('draft.' + conversation)); } catch {}
  }
  function clearSentDraft(conversation: string, text: string, draftText?: string) {
    const held = draft(conversation)?.text;
    if (!held) return;
    if (held === text || (draftText !== undefined && held === draftText)) {
      keepDraft(conversation, {text: '', spoken: false});
    }
  }
  function dropDrafts() { drafts.clear(); removeDrafts(null); }

  function adoptScope(value: unknown) {
    if (typeof value !== 'string' || !SCOPE.test(value) || value === state.scope) return;
    state.scope = value;
    // Another membership now uses this tab.
    drafts.clear(); removeDrafts(value);
    // Previews from before scoping belong to whoever used this browser last
    // and hold message text, so they are dropped. Conversation pointers are no
    // longer kept: the server names the member's newest conversation (ADR 0106).
    try {
      for (const key of Object.keys(localStorage)) {
        if (/^ap\.(?:[0-9a-f]{24}\.)?last\.|^ap\.preview\./.test(key)) localStorage.removeItem(key);
      }
    } catch {}
  }

  // True once the saved conversation has been "not found" for the grace period.
  // The first refusal is recorded, so a reload does not restart the clock.
  function missingLongEnough(id: string) {
    const first = Number(recall('missing.' + id)) || 0;
    const now = Date.now();
    if (!first || first > now) { remember('missing.' + id, String(now)); return false; }
    return now - first >= MISSING_GRACE_MS;
  }

  return {adoptScope, remember, recall, forget, noteTab, tabNote, draft, keepDraft, clearSentDraft, dropDrafts, missingLongEnough};
}

export type ChatTransport = {
  authorize: () => Promise<void>;
  waitForActivityAuthorization: (signal?: AbortSignal) => Promise<void>;
  request: <T = unknown>(action: string, body: unknown, refresh?: boolean, signal?: AbortSignal, onResponse?: (response: Response) => void) => Promise<T>;
  submit: (body: Pending, attempt: number, draftText?: string) => Promise<boolean>;
  warmup: () => void;
  hint: () => void;
  activeContexts: () => Promise<Active[]>;
  activeTarget: (id: string) => Promise<string>;
};

export type ChatViews = {
  view: HistoryViewHandle;
  routinesView: RoutinesViewHandle | null;
  jobsView: JobsViewHandle | null;
  skillsView: SkillsViewHandle | null;
  botsView: BotsViewHandle;
};

export type ChatOps = {
  signedOut: () => void;
  acceptPage: (data: Page, active?: PageHistory | null) => Promise<Turn[] | null>;
  readHistory: (owner: string | null) => Promise<Turn[] | null>;
  render: (read: Turn[] | null, fromCache?: boolean) => void;
  stopRunning: () => Promise<void>;
  submitText: (text: string, files?: File[], spoken?: boolean) => Promise<boolean>;
  open: (id: string) => Promise<void>;
  openWithRetry: (target: string, current: () => boolean) => Promise<OpenRetryResult>;
  openLive: (dead: string) => Promise<boolean>;
  newConversation: () => Promise<void>;
  resetBotContext: (botId: string) => Promise<void>;
  selectBot: (id: string) => Promise<void>;
  prefetchBot: (id: string) => void;
  fetchConversationBot: (owner: string) => Promise<BotLookup | null>;
  showBot: (tries?: number, prefetched?: Promise<BotLookup | null>) => Promise<void>;
  refreshBots: () => Promise<void>;
  renderRail: () => void;
  refreshConversations: () => Promise<void>;
  refreshBotConversations: (bot: string) => Promise<string | null>;
  showTitle: () => void;
  reconcileActive: () => Promise<void>;
  newestLive: () => string | null;
  rememberedBot: () => Bot | undefined;
  openingContext: () => string | null;
  refreshSchedules: (attempt: number) => Promise<void>;
  refreshJobs: (attempt: number) => Promise<void>;
  seedSkillsFromCache: (owner: string, botId: string | null, attached: Skill[] | null) => void;
  refreshSkills: (attempt: number) => Promise<void>;
  refreshSelectedSkills: (attempt: number, bot: string, serial?: number, showFailure?: boolean, fresh?: boolean) => Promise<void>;
  catalogSkills: (query: string, browse?: boolean) => Promise<CatalogSkill[]>;
  selectCatalogSkill: (bot: string, name: string, found?: CatalogSkill[], replace?: boolean) => Promise<{skill: CatalogSkill | null; refused: string}>;
  templateSkillsReady: () => Promise<void>;
  applyTemplateSkills: () => Promise<void>;
  resubscribe: () => void;
  watch: (attempt: number, revalidateOnFail?: boolean) => Promise<void>;
  reconcileVisibleTurn: (force?: boolean) => Promise<void>;
};

export type ChatContext = {
  page: ChatPage;
  state: ChatState;
  storage: ChatStorage;
  cache: ChatCache;
  composer: ComposerHandle;
  computerStart: ComputerStartHandle;
  status: (text: string) => void;
  failure: (message: string) => void;
  drawHeader: () => void;
  transport: ChatTransport;
  views: ChatViews;
  ops: ChatOps;
};
