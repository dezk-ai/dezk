/* The chat page's conversation controller (ADR 0084 standalone entry).
 *
 * A faithful port of tenancy/static/tenancy/chat.js: the dated comments are that
 * file's incident history and each rule is kept as it was. The page elements are
 * injected, so the standalone application and the test harness drive the same
 * controller; the template page was removed in ADR 0084 step 4b. It holds no authority: the chat edge authorizes every call. */
import {rememberConversationAgent} from './share-agent';
import {slotText, useSlot} from './slots';
import {mount} from './chat-mount';
import {mountComposer, type RunningTurn} from './composer';
import {forgetRunningReplies, stopReading} from './read-aloud';
import {mountRoutines} from './routines';
import type {RoutineEditResult} from './routine-edit';
import {ACTIVITY_EVENT, turnActivity} from './status-pills';
import {failed, paused, running, turnState, type ChatTurn} from './turn';
import {CommandRefused, done, setCommandHandler, setSkillAttacher, setSkillCommands} from './chat-commands';
import {addLocalNotice} from './command-notices';
import {CONTINUE_TEXT} from './text';
import {RUN_STOP_EVENT, RUN_STRIP_EVENT, type RunStripDetail} from './run-strip';
import {mountSkills, type PublicSearch, type Skill} from './skills';
import {readCatalogSkillText} from './skill-pane';
import {knownPersonalSkills, subscribePersonalSkills, type PersonalSelection} from './personal-skills';
import type {Proposal} from './bot-proposals';
import type {SkillDraft} from './skill-draft';
import {mountBots, type Bot} from './bots';
import {setAgentLookup} from './agent-directory';
import {GETTING_STARTED, TEMPLATES, templateInstructions, templateSkills} from './bot-presets';
import {renameConversation, setConversationTitle, setRenamer, TitleRefused} from './conversation-title';
import {SearchRefused, setResultOpener, setSearcher, type SearchResult} from './conversation-search';
import {PAST_EVENT, setPastLister, setPastRenamer, setReopener, type PastConversation} from './past-conversations';
import {NOTES_OFF, NotesError, appendNote, notesStartFailure} from './workspace-notes';
import {startComputer} from './computer-state';
import {typingStart} from './typing-start';
import {openBeside} from './panes';
type Recent = {conversation: string; bot: string | null; turns: number; updated: number | null; title: string; renamed?: boolean};
import {PageHistory, type Page, type Turn} from './history';
import {formatRoute, parseRoute} from './route';
import {setTurnActive} from './turn-activity';
import {clientVersion, post, retry, singleFlight, sleep, type ClientError, upload} from './client';
import {requestServiceProbe} from './service-health';
import {readWithTimeout} from './read-timeout';
import {noteAccount, noteAccountPush, noteChanged, noteFeed, notePush} from './feed';
import {forgetBotModel} from './model-pill';
import {setPageReader} from './page-reader';
/** The chat edge reads that the page's reader offers in every edition (ADR 0178, 0228). `run_usage` gives the open
 * per-turn token and cost line. docs/editions.md (amendment of 2026-11-26): an extension's `page.read` entries add their own
 * `actions` and the `retried` reads that a fresh enrollment can refuse once. */
const OPEN_READS: readonly string[] = ['activity_state', 'activity_ack', 'activity_stop',
  'room_reviews', 'shown_versions', 'conversation_files', 'run_usage'];
const pageReads = (field: 'actions' | 'retried') =>
  useSlot('page.read').flatMap(entry => (entry.data as Partial<Record<typeof field, readonly string[]>> | undefined)?.[field] ?? []);

export type ChatPage = {
  /** The conversation list's container. */
  history: HTMLElement;
  /** The composer's container. */
  composer: HTMLElement;
  /** The routines panel, when the page has one. */
  schedules?: HTMLElement | null;
  /** The conversation skills drawer's container, when the page has one. */
  skills?: HTMLElement | null;
  /** The selected bot's skill list beside its routines. */
  /** Opens skill management from the bot context panel. */
  openSkills?: () => void;
  /** Opens Manage computer in the panel's Computer tab, where the member restarts the computer. */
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

type Pending = {conversation: string; request: string; text: string; attachments?: string[]; spoken?: true};

const uuid = (value: unknown): value is string =>
  typeof value === 'string' && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(value);
const SCOPE = /^[0-9a-f]{24}$/;
// A saved conversation the host keeps answering "not found" for this long,
// across reloads, is dropped. Not sooner: a restarted host refuses reads while
// it publishes the login again (about six seconds, 2026-09-20).
const MISSING_GRACE_MS = 60_000;
const linkedConversation = () => parseRoute(location.hash).conversation;
const DEAD_BOT_NOTICE = 'The agent for that conversation is no longer available; your latest conversation was opened.';
const NO_LIVE_BOT = 'All your agents are suspended, so no other conversation was opened. Your saved history is retained. Ask your company administrator to resume an agent.';
const OPEN_FAILED = 'Your latest conversation could not be opened. Choose an agent from the sidebar, or reload this page to try again.';

/** What a failed chat request means for the member: a passing fault, ended access or a refusal. */
function chatFailure(status?: number) {
  const retained = 'Your saved history is retained.';
  if (status === undefined || status >= 500) return `Chat could not reach the service. Try again in a moment. ${retained}`;
  if (status === 403 || status === 404) return `You no longer have access to this chat. ${retained}`;
  return `This request could not be completed. Try again; if it repeats, tell your company administrator. ${retained}`;
}

export function startChat(page: ChatPage) {
  // The unsent text of each conversation of this page, so a member who moves to another conversation finds it on return.
  // ADR 0305: each draft keeps whether dictation wrote it, so the mark returns with the text.
  const drafts = new Map<string, {text: string; spoken: boolean}>();
  const composer = mountComposer(page.composer, {submit: submitText, create: newConversation, error: failure, warmup, stop: stopRunning,
    typed: (text, spoken) => { if (!conversation) return; if (text) drafts.set(conversation, {text, spoken}); else drafts.delete(conversation); }});
  const {history, status: setStatus} = page;
  const status = (text: string) => setStatus(text);
  let selectedBot = '';
  let token = '', conversation: string | null = null, pending: Pending | null = null, pendingFilesKey = '';
  let stream: AbortController | null = null, epoch = 0, stopped = false;
  // ADR 0178: the room and activity panes' subscriptions, carried by the window's one stream.
  type WindowSubscription = {subscription: object; data: (value: unknown) => void; end: (error?: Error) => void};
  const windowSubscriptions = new Map<string, WindowSubscription>();
  let resubscribing = false;
  const resubscribe = () => { if (stream && !stream.signal.aborted) { resubscribing = true; stream.abort(); } };
  let lastStreamByteAt = Date.now(), lastHistoryAt = Date.now(), reconciling = false;
  // The edge's proof of the state this page last read in full; a
  // reconnect that sends it skips the history read while nothing changed.
  let resumeToken = '';
  let currentBot: string | null = null, knownBots: Bot[] = [], botsLoaded = false;
  let conversationBotAvailable = false;
  // ADR 0243: this agent's turn starts the computer at the first tool that needs it, so typing does not.
  let computerOnDemand = false;
  // The open conversation's bot answered "not found": it was deleted, unshared
  // or left. Its header, as the controller last drew it, for a room to restore.
  let conversationBotMissing = false;
  let header: {name: string | null; caption: string} = {name: null, caption: 'Cloud computer'};
  // A room (ADR 0133) or the Admin assistant (ADR 0155) drawn over the chat owns the header until it closes.
  // An assistant that an extension adds to the rail sets its own class.
  const roomOpen = () => document.body.classList.contains('room-open') || document.body.classList.contains('assistant-open');
  const extensionAssistantOpen = () => document.body.classList.contains('extension-assistant-open');
  let lastWarmup = -Infinity;
  // Owner request 2026-10-23: the first keystroke starts the member's own computer through the
  // Files start route when it is off. That start has no unused-session limit, so the ADR 0183
  // hint is sent only when Files cannot tell the computer's state.
  const computerStart = typingStart(note => composer.showStart(note));
  function warmup() {
    if (!token || !conversation || stopped || roomOpen() || document.hidden || computerOnDemand) return;
    if (!currentBot || !conversationBotAvailable || extensionAssistantOpen()) { hint(); return; }
    const owner = conversation;
    void computerStart.typed().then(result => { if (result === 'unavailable' && owner === conversation) hint(); });
  }
  function hint() {
    if (!token || !conversation || stopped || roomOpen() || document.hidden) return;
    const now = performance.now();
    if (now - lastWarmup < 60_000) return;
    lastWarmup = now;
    // No draft or identity fields. This hint never delays Send or retries.
    void post('/chat/api/warmup', token).catch(() => {});
  }
  function drawHeader() {
    if (roomOpen() || extensionAssistantOpen()) return;
    page.botLine(header.name);
    window.dispatchEvent(new CustomEvent('platform-desktop-caption', {detail: header.caption}));
    page.caption(header.caption);
  }
  const SENT_HOLD_MS = 60_000;
  const unavailableBotMessage = 'This agent is unavailable. Choose an agent from the sidebar to continue. Your saved history is retained.';
  const botNames = () => Object.fromEntries(knownBots.filter(bot => bot.bot_version).map(bot => [bot.bot_version!, bot.name]));
  let pages: PageHistory | null = null;
  let lastTurns: Turn[] = [], railRunning = false;
  // The conversation pointers this browser keeps are filed under the signed-in
  // membership's opaque scope from /chat/authorize. One browser can sign in as
  // several people; unscoped, the page reopened another account's conversation,
  // which the edge rightly answers as not found (2026-09-25). A convenience only:
  // the edge authorizes every read.
  let scope = '';
  const storageKey = (key: string) => 'ap.' + (scope ? scope + '.' : '') + key;
  const remember = (key: string, value: string) => { try { localStorage.setItem(storageKey(key), value); } catch (_) {} };
  const recall = (key: string) => { try { return localStorage.getItem(storageKey(key)); } catch (_) { return null; } };
  const forget = (key: string) => { try { localStorage.removeItem(storageKey(key)); } catch (_) {} };
  // Whether the address names a link the person followed or a
  // conversation this tab opened itself is kept for the tab, so a reload gives
  // the same answer. The browser's navigation type called a reload of a
  // followed link a reload, and the page moved away from it.
  const noteTab = (key: string, value: string) => { try { sessionStorage.setItem(storageKey(key), value); } catch (_) {} };
  const tabNote = (key: string) => { try { return sessionStorage.getItem(storageKey(key)); } catch (_) { return null; } };
  // A choice the person made (a bot, a new conversation, a followed link) ends
  // the start-up tries: they never open the saved conversation over it.
  let superseded = false;
  // Requests the host has not yet answered, and the way out of waiting for the current one.
  const admitting = new Set<string>();
  let leaveSubmission = () => {};
  let retried: string[] | undefined;
  // The conversation this page last wrote into the URL itself: its hashchange
  // is not a link the person followed.
  let routed: string | null = null;
  function adoptScope(value: unknown) {
    if (scope || typeof value !== 'string' || !SCOPE.test(value)) return;
    scope = value;
    // Previews from before scoping belong to whoever used this browser last
    // and hold message text, so they are dropped. Conversation pointers are no
    // longer kept: the server names the member's newest conversation (ADR 0106).
    try {
      for (const key of Object.keys(localStorage))
        if (/^ap\.(?:[0-9a-f]{24}\.)?last\.|^ap\.preview\./.test(key)) localStorage.removeItem(key);
    } catch (_) {}
  }
  // True once the saved conversation has been "not found" for the grace period.
  // The first refusal is recorded, so a reload does not restart the clock.
  function missingLongEnough(id: string) {
    const first = Number(recall('missing.' + id)) || 0, now = Date.now();
    if (!first || first > now) { remember('missing.' + id, String(now)); return false; }
    return now - first >= MISSING_GRACE_MS;
  }
  const view = mount(history, {
    actions: {
      openModelKeys: page.openModelKeys,
      // A retry sends the files the failed turn carried, by their stored identifiers.
      retry: (text: string, attachments?: string[]) => { retried = attachments; return composer.submit(text); },
      // ADR 0133, 2026-10-10: share a finished answer to a room, after a preview.
      // ADR 0133, 2026-10-11: and approve the room a private routine posts to.
      room: async (action: 'rooms' | 'room_share_preview' | 'room_share' | 'schedules' | 'schedule_room',
                   values: Record<string, unknown>) => {
        const result = await request(action, values);
        if (action === 'schedule_room' && !stopped) void refreshSchedules(epoch);
        return result;
      },
      // ADR 0052 amendment 2026-10-08: a bot's proposed instructions, read and decided by its owner.
      proposal: (id: string) => request<Proposal>('bot_proposal', {proposal: id}),
      decideProposal: async (id: string, decision: 'approve' | 'decline') => {
        const result = await request<Proposal>('bot_proposal_decide', {proposal: id, decision});
        void refreshBots();
        return result;
      },
      // ADR 0202 /learn: the member's own inactive drafts; Save writes through the Files edge.
      skillDraft: (owner: string, id: string) => request<SkillDraft>('learn_draft', {conversation: owner, draft: id}),
      closeSkillDraft: (owner: string, id: string) => request('learn_draft_close', {conversation: owner, draft: id}),
      // ADR 0202 note 2026-10-21: a saved draft is also selected for the conversation's bot,
      // only when the member owns it; the content service checks the owner again.
      addSkillToBot: async (owner: string, name: string, description: string) => {
        const bot = currentBot;
        const shown = bot ? knownBots.find(item => item.id === bot && !item.shared) : undefined;
        if (stopped || owner !== conversation || !bot || !shown) return null;
        const attempt = epoch;
        const result = await request<{refused?: string} | null>('bot_personal_select', {bot, name, description: description.slice(0, 1024)});
        if (!stopped && attempt === epoch) void refreshSkills(attempt);
        return {bot: shown.name || 'this agent', refused: typeof result?.refused === 'string' ? result.refused : undefined};
      },
      openSkills: () => page.openSkills?.(),
      openComputers: page.openComputers ? () => page.openComputers?.() : undefined,
      queue: async (owner: string, turn: ChatTurn) => {
        if (stopped || owner !== conversation) throw new Error('Conversation changed.');
        await request('submit', {conversation: owner, request: turn.request, text: turn.text});
        const turns = await readHistory(owner);
        if (!stopped && owner === conversation) render(turns);
      },
    },
    loadOlder: async () => {
      const owner = conversation, active = pages;
      if (!active) return;
      await active.older();
      if (!stopped && owner === conversation && active === pages) render(active.turns);
    },
  });
  function signedOut() {
    stopped = true; ++epoch; stream?.abort();
    window.dispatchEvent(new Event('platform-signed-out'));
    pages = null; lastTurns = [];
    view.clear(); composer.setDraft(''); drafts.clear();
    routinesView?.update('', null); renderRail();
    composer.setAvailability({disabled: true, canCreate: false, running: null});
    status('Signed out');
    failure('Your sign-in has ended. Reload this page and sign in again.');
  }
  async function acceptPage(data: Page, active = pages) {
    if (!active) return null;
    await active.snapshot(data);
    if (stopped || active !== pages) return null;
    lastHistoryAt = Date.now();
    return active.turns;
  }
  async function readHistory(owner: string | null) {
    if (owner !== conversation || stopped) return null;
    const active = pages;
    const data = await request<Page>('history_page', {conversation: owner, before: null, limit: 50});
    return acceptPage(data, active);
  }

  function failure(message: string) { page.failure(message); }
  async function request<T = unknown>(action: string, body: unknown, refresh = true, signal?: AbortSignal): Promise<T> {
    const activityRead = action === 'activity_state';
    try {
      return await (activityRead
        ? readWithTimeout(attempt => post<T>('/chat/api/' + action, token, {body, signal: attempt}), signal)
        : post<T>('/chat/api/' + action, token, {body, signal}));
    }
    catch (exc) {
      const error = exc as ClientError;
      if (activityRead && ['AbortError', 'TimeoutError'].includes(error.name)) throw error;
      if (error.signedOut) { signedOut(); throw error; }
      if (error.status === 403 && refresh) {
        if (activityRead) await waitForActivityAuthorization(signal);
        else await authorize();
        return request<T>(action, body, false, signal);
      }
      throw Object.assign(new Error(chatFailure(error.status)), {status: error.status});
    }
  }

  async function submit(body: Pending, attempt: number) {
    // Only this idempotent admission is retried, with its original request key.
    // The host stores the turn before it answers, which can take seconds while the computer starts.
    // Leaving the conversation frees the composer, and the admission continues so the message is not parked.
    const left = new Promise<boolean>(resolve => { leaveSubmission = () => resolve(false); });
    admitting.add(body.request);
    try {
      const admitted = retry(() => request('submit', body), {
        active: () => !stopped,
        // 503 is a lapse of the host's published freshness (a barrier, a
        // slow publisher cycle) and clears within a cycle or two: keep
        // asking for about twenty seconds before giving the person the
        // "Queue saved turn" button. 403 is re-authorized, briefly.
        delay: (error, attempts) => error.status === 503 ? (attempts < 12 ? Math.min(150 * 2 ** attempts, 3000) : null)
          : attempts < 3 && error.status === 403 ? 150 * 2 ** attempts : null,
      }).then(() => true).finally(() => admitting.delete(body.request));
      admitted.catch(() => {});  // after the member has left, the turn's Send now reports this
      await Promise.race([admitted, left]);
      return !stopped && attempt === epoch;
    } catch (error) {
      if (stopped || attempt !== epoch) return false;
      throw error;
    }
  }
  const schedules = page.schedules || null;
  const routinesView = schedules && mountRoutines(schedules, {
    add: () => { composer.setDraft('Every weekday at 9:00, wake up and '); composer.focus(); },
    cancel: async (owner, id) => {
      if (stopped || owner !== conversation) throw new Error('Conversation changed.');
      const attempt = epoch;
      await request('schedule_cancel', {conversation: owner, schedule: id});
      if (!stopped && attempt === epoch) await refreshSchedules(attempt);
    },
    // ADR 0042, 2026-10-12: the owner pauses or resumes a repeating routine.
    pause: async (owner, id, paused) => {
      if (stopped || owner !== conversation) throw new Error('Conversation changed.');
      const attempt = epoch;
      await request('schedule_pause', {conversation: owner, schedule: id, paused});
      if (!stopped && attempt === epoch) await refreshSchedules(attempt);
    },
    // The owner previews an edit, then saves it from the revision the form shows.
    preview: async (owner, id, spec, timezone) => {
      if (stopped || owner !== conversation) throw new Error('Conversation changed.');
      return request<RoutineEditResult>('schedule_preview', {conversation: owner, schedule: id, spec, timezone});
    },
    edit: async (owner, id, revision, spec, timezone) => {
      if (stopped || owner !== conversation) throw new Error('Conversation changed.');
      const attempt = epoch;
      const result = await request<RoutineEditResult>('schedule_edit', {conversation: owner, schedule: id, revision, spec, timezone});
      if ((result?.saved || result?.conflict) && !stopped && attempt === epoch) await refreshSchedules(attempt);
      return result;
    },
    // ADR 0133, 2026-10-11: the owner approves the room a routine posts to.
    room: async (owner, id, digest) => {
      if (stopped || owner !== conversation) throw new Error('Conversation changed.');
      const attempt = epoch;
      const result = await request<{approved?: boolean}>('schedule_room', {conversation: owner, schedule: id, decision: 'approve', digest});
      if (!stopped && attempt === epoch) await refreshSchedules(attempt);
      return result;
    },
  });
  // ADR 0091: skills the person attaches to the open conversation from the
  // hub; one click attaches, a click on an attached one reminds the bot.
  async function removeBotSkill(bot: string, name: string, source: string) {
    if (stopped || bot !== currentBot) throw new Error('Agent changed.');
    const attempt = epoch;
    // ADR 0202: a personal row removes the selection only; the file stays on the computer.
    if (source === 'personal') await request('bot_personal_remove', {bot, name});
    else await request(source === 'platform' || source === 'company'
      ? 'bot_skill_catalog_remove' : 'bot_skill_remove', {bot, name});
    if (!stopped && attempt === epoch) await refreshSkills(attempt);
  }
  async function detachSkill(owner: string, name: string, source = '') {
    if (stopped || owner !== conversation) throw new Error('Conversation changed.');
    const attempt = epoch;
    // ADR 0202 note 2026-10-21: a personal skill that a skill command attached has its own action.
    await request(source === 'personal' ? 'skill_personal_detach' : 'skill_detach', {conversation: owner, name});
    if (!stopped && attempt === epoch) await refreshSkills(attempt);
  }
  // After a personal selection changes in the drawer, the compact tab reads it again.
  const refreshAfter = async <T>(change: Promise<T>) => {
    const attempt = epoch;
    const value = await change;
    if (!stopped && attempt === epoch) void refreshSkills(attempt);
    return value;
  };
  const skillsView = page.skills ? mountSkills(page.skills, {
    remind: async (owner: string, name: string) => {
      if (stopped || owner !== conversation) throw new Error('Conversation changed.');
      await request('skill_remind', {conversation: owner, request: crypto.randomUUID(), name});
    },
    detach: detachSkill,
    selectForBot: async (bot: string, owner: string, name: string) => {
      if (stopped || owner !== conversation || bot !== currentBot) throw new Error('Conversation changed.');
      const attempt = epoch;
      const result = await request<{refused?: string}>('bot_skill_select', {bot, conversation: owner, name});
      if (!stopped && attempt === epoch) await refreshSkills(attempt);
      return result;
    },
    removeFromBot: removeBotSkill,
    // ADR 0269: the switch uses the owner-checked action of /skills add.
    catalog: (query: string) => catalogSkills(query, true),
    publicSkills: async (query: string) => {
      const response = await fetch('/skills/public.json?q=' + encodeURIComponent(query), {credentials: 'same-origin'});
      const value = response.ok ? await response.json().catch(() => null) : null;
      if (!Array.isArray(value?.skills)) throw new Error('Public skills are unavailable.');
      return value as PublicSearch;
    },
    installPublic: async (bot: string, identifier: string) => {
      const owner = await request('ensure', {bot});
      if (typeof owner !== 'string' || !owner) throw new Error('Invalid conversation.');
      // Never replay this mutation, including after a refused or lost reply.
      await request('skill_install_request', {conversation: owner, request: crypto.randomUUID(), identifier}, false);
    },
    skillText: readCatalogSkillText,
    addToBot: async (bot: string, name: string) => {
      if (stopped || bot !== currentBot) throw new Error('Agent changed.');
      const attempt = epoch;
      const {refused} = await selectCatalogSkill(bot, name);
      if (!stopped && attempt === epoch) await refreshSkills(attempt);
      return refused ? {refused} : {};
    },
    updateSkill: (bot: string, name: string) => updateBotSkill(bot, name),
    updateAllSkills: (bot: string) => updateAllSkills(bot),
    catalogSkillsOf: (bot: string) => knownBots.find(item => item.id === bot)?.catalog_skills === true,
    setCatalogSkills: async (bot: string, on: boolean) => {
      if (stopped || bot !== currentBot) throw new Error('Agent changed.');
      await request('bot_catalog_skills', {bot, on});
      await refreshBots();
    },
    // ADR 0202: the bot owner's personal selections; the content service checks the owner.
    personal: {
      list: (bot: string) => request<PersonalSelection[]>('bot_personal_skills', {bot}),
      select: (bot: string, name: string, description: string) =>
        refreshAfter(request<{refused?: string}>('bot_personal_select', {bot, name, description: description.slice(0, 1024)})),
      remove: async (bot: string, name: string) => { await refreshAfter(request('bot_personal_remove', {bot, name})); },
      forget: async (name: string) => { await refreshAfter(request('personal_skill_forget', {name})); },
      botName: (bot: string) => knownBots.find(item => item.id === bot)?.name || 'this agent',
    },
  }) : null;
  let skillRead = 0, selectedSkillRead = 0;
  // ADR 0202 note 2026-10-21: skill commands come from the same three reads as the Skills tab,
  // in its order: conversation attachments, personal selections, then catalog selections.
  // ADR 0202 note 2026-10-21 (all personal skills): with the member's own bot, every other
  // personal skill from the last skills list of this page session also has a command, after
  // the others. Its command first attaches the skill to this conversation. With a shared bot,
  // or before any list answered, only the skills above have commands.
  let commandScope = '';
  let commandSkills = {attached: [] as Skill[], personal: [] as PersonalSelection[], selected: [] as Skill[], owned: false};
  function publishSkillCommands(change: Partial<typeof commandSkills>) {
    commandSkills = {...commandSkills, ...change};
    const known = commandSkills.owned ? knownPersonalSkills() || [] : [];
    setSkillCommands([
      ...commandSkills.attached.map(skill => ({name: skill.name, description: skill.description,
        kind: skill.source === 'personal' ? 'personal' as const : 'catalog' as const})),
      ...commandSkills.personal.map(item => ({name: item.name, description: item.description, kind: 'personal' as const})),
      ...commandSkills.selected.map(skill => ({name: skill.name, description: skill.description, kind: 'catalog' as const})),
      ...known.filter(item => item.state === 'ok').map(item => ({name: item.name, description: item.description,
        kind: 'personal' as const, attaches: true})),
    ]);
  }
  subscribePersonalSkills(() => { if (!stopped) publishSkillCommands({}); });
  // The attach of a skill command: the content service checks the conversation and the bot owner.
  setSkillAttacher(async (name: string) => {
    const owner = conversation, bot = currentBot, attempt = epoch;
    if (stopped || !owner || !bot || !knownBots.some(item => item.id === bot && !item.shared))
      throw new CommandRefused('Your skills can be attached only in a conversation with your own agent.');
    const skill = (knownPersonalSkills() || []).find(item => item.name === name);
    const result = await request('skill_personal_attach', {conversation: owner, name,
      description: (skill?.description || '').slice(0, 1024)}) as {refused?: string} | null;
    // Another page may have attached it already; the command then only sends the message.
    if (typeof result?.refused === 'string' && result.refused !== 'That skill is already attached to this conversation.')
      throw new CommandRefused(`${result.refused} Nothing was sent.`);
    if (stopped || attempt !== epoch || owner !== conversation) throw new CommandRefused('The conversation changed. Nothing was sent.');
    void refreshSkills(attempt);
  });
  async function refreshSelectedSkills(attempt: number, bot: string, serial: number, showFailure = false) {
    const selection = ++selectedSkillRead;
    try {
      const items = await request('bot_skills', {bot});
      if (attempt === epoch && !stopped && serial === skillRead && selection === selectedSkillRead
          && bot === currentBot) {
        const list = Array.isArray(items) ? items as Skill[] : [];
        skillsView?.bot(bot, true, list);
        publishSkillCommands({selected: list});
        if (await repairSelections(bot, list)) void refreshSelectedSkills(attempt, bot, serial, showFailure);
        else {
          const updates = await skillUpdates(list);
          if (attempt === epoch && !stopped && selection === selectedSkillRead && bot === currentBot) {
            skillUpdateTargets = updates;
            skillsView?.updates([...updates.keys()]);
            // The agent's Skills tab button says how many skills have a newer revision.
            window.dispatchEvent(new CustomEvent('platform:skill-updates', {detail: {bot, count: updates.size}}));
          }
        }
      }
    } catch (_) {
      if (showFailure && attempt === epoch && !stopped && serial === skillRead
          && selection === selectedSkillRead && bot === currentBot) {
        skillsView?.bot(bot, true, []);
      }
    }
  }
  /* Owner decision: an agent keeps its selected revision until its owner chooses a newer one, so a
   * catalog change never alters an agent by itself. The target stays in the selected skill's own scope. The
   * content service checks the selection. A failed read shows no button. */
  let skillUpdateTargets = new Map<string, CatalogSkill>();
  async function skillUpdates(items: Skill[]) {
    const pinned = new Map(items.flatMap(item => {
      const revision = /@(\d+)$/.exec(item.identifier)?.[1];
      return revision && (item.source === 'platform' || item.source === 'company')
        ? [[item.name, {scope: item.source, revision: Number(revision)}] as const] : [];
    }));
    const updates = new Map<string, CatalogSkill>();
    if (!pinned.size) return updates;
    try {
      const response = await fetch('/skills/catalog.json?names=' + encodeURIComponent([...pinned.keys()].join(',')),
        {credentials: 'same-origin'});
      const value = response.ok ? await response.json() as {skills?: CatalogSkill[]} : null;
      for (const skill of value?.skills ?? []) {
        const selected = pinned.get(skill.name);
        if (selected && selected.scope === skill.scope && skill.revision > selected.revision) updates.set(skill.name, skill);
      }
    } catch (_) { /* The next read tries again. */ }
    return updates;
  }
  async function updateBotSkill(bot: string, name: string) {
    const refused = await updateOneSkill(bot, name);
    if (refused) throw new Error(refused);
    void refreshSelectedSkills(epoch, bot, skillRead, true);
  }
  /* Update all moves each Company selection with a newer revision through the same owner-checked
   * action as one Update, one skill at a time, and reads the list once at the end. */
  async function updateAllSkills(bot: string) {
    const refused: string[] = [];
    for (const name of [...skillUpdateTargets.keys()]) {
      if (stopped || bot !== currentBot) break;
      try { const reason = await updateOneSkill(bot, name); if (reason) refused.push(name); }
      catch (_) { refused.push(name); }
    }
    void refreshSelectedSkills(epoch, bot, skillRead, true);
    return refused;
  }
  async function updateOneSkill(bot: string, name: string) {
    const target = skillUpdateTargets.get(name);
    return (await selectCatalogSkill(bot, name, target ? [target] : undefined, true)).refused;
  }
  /* Owner decision: a selected Platform or Company skill whose exact revision no longer exists, for
   * example after a catalog sync, is selected again at its current revision, through the same owner-checked
   * action with `replace`. It is tried once per agent and skill in this page, so a skill the company no longer
   * offers is not asked again. This grants nothing: the content service checks each selection. */
  const repairTried = new Set<string>();
  async function repairSelections(bot: string, items: unknown[]) {
    const broken = items.filter((item): item is {name: string; source: string} => {
      const value = item as {name?: unknown; source?: unknown; unavailable?: unknown} | null;
      return !!value && value.unavailable === true && typeof value.name === 'string'
        && (value.source === 'platform' || value.source === 'company') && !repairTried.has(`${bot} ${value.name}`);
    });
    let repaired = false;
    for (const item of broken) {
      repairTried.add(`${bot} ${item.name}`);
      try {
        const {skill, refused} = await selectCatalogSkill(bot, item.name, undefined, true);
        if (skill && !refused) repaired = true;
      } catch (_) { /* Tried again on the next page load. */ }
    }
    return repaired;
  }
  // ADR 0202: the owner's personal selections come from the selection store, not the computer.
  // A failed read leaves the other rows and shows a small note.
  async function refreshPersonalSelections(attempt: number, bot: string, serial: number) {
    let items: unknown = null;
    try { items = await request('bot_personal_skills', {bot}); } catch (_) { items = null; }
    if (attempt !== epoch || stopped || serial !== skillRead || bot !== currentBot) return;
    publishSkillCommands({personal: Array.isArray(items) ? items as PersonalSelection[] : []});
  }
  async function refreshSkills(attempt: number) {
    const owner = conversation, serial = ++skillRead;
    const bot = currentBot || '';
    const botOwned = !!bot && knownBots.some(item => item.id === bot && !item.shared);
    ++selectedSkillRead;
    skillsView?.bot(bot, botOwned, null);
    window.dispatchEvent(new CustomEvent('platform:skill-updates', {detail: {bot, count: 0}}));
    skillsView?.assistant(knownBots.some(item => item.id === bot && !!item.kind));
    // Another bot or conversation drops the old skill commands before its own reads return.
    if (commandScope !== `${bot} ${owner || ''} ${botOwned}`) {
      commandScope = `${bot} ${owner || ''} ${botOwned}`;
      publishSkillCommands({attached: [], personal: [], selected: [], owned: botOwned && !!owner});
    }
    if (botOwned) void refreshSelectedSkills(attempt, bot, serial, true);
    if (botOwned) void refreshPersonalSelections(attempt, bot, serial);
    skillsView?.company([]);
    try {
      const items = await request('skills', {conversation: owner});
      if (attempt !== epoch || stopped || serial !== skillRead || !Array.isArray(items)) return;
      skillsView?.update(owner!, items as Skill[]);
      publishSkillCommands({attached: items as Skill[]});
    } catch (_) {
      if (attempt === epoch && !stopped && serial === skillRead) {
        skillsView?.update(owner!, null, 'Skills are temporarily unavailable. Reconnecting…');
      }
    }
  }
  const botsView = mountBots({
    computerSetup: page.computerSetup,
    choose: selectBot,
    reset: resetBotContext,
    mutate: async (action, payload) => {
      if (stopped) throw new Error('Signed out.');
      const deletingOpen = action === 'bot_delete' && (payload.bot === currentBot || payload.bot === selectedBot);
      const result = await request(action, payload);
      // A deleted agent's model pick would keep one of the member's places for its own model.
      if (action === 'bot_delete' && typeof payload.bot === 'string') void forgetBotModel(payload.bot);
      await refreshBots();
      if (deletingOpen) {
        const fallback = knownBots.find(bot => bot.default)?.id || knownBots[0]?.id;
        if (fallback && fallback !== payload.bot) void selectBot(fallback);
      }
      return result;
    },
  });
  let scheduleRead = 0, botRead = 0, listRead = 0;
  // Schedules change with a turn's outcome, not with each streamed chunk:
  // they are read again only when a turn arrives or its outcome changes.
  let scheduleSignature = '';
  const outcomes = (turns: {message?: unknown; outcome?: unknown}[] | null) =>
    (turns || []).map(turn => `${turn.message}:${turn.outcome}`).join('|');
  // The server's current context for each bot, including a newly reset empty one.
  // Null until the first list answers: the page cannot tell "none" from "not yet".
  let recent: Recent[] | null = null;
  async function refreshConversations() {
    const serial = ++listRead;
    let items: unknown;
    try { items = await request('conversations', {}); } catch (_) { return; }
    if (stopped || serial !== listRead || !Array.isArray(items)) return;
    recent = (items as Recent[]).filter(item => uuid(item?.conversation));
    showTitle();
  }
  // ADR 0202 amendment of 2026-10-21: the open conversation's title, from the server's list.
  function showTitle() {
    const entry = conversation ? recent?.find(item => item.conversation === conversation) : undefined;
    setConversationTitle({conversation, title: entry ? (typeof entry.title === 'string' ? entry.title : '') : null,
      renamed: entry?.renamed === true});
  }
  async function refreshBotConversations(bot: string) {
    const items = await request('conversations', {bot});
    if (stopped || !Array.isArray(items)) return null;
    const valid = (items as Recent[]).filter(item => uuid(item?.conversation) && item.bot === bot);
    recent = [...(recent || []).filter(item => item.bot !== bot), ...valid];
    showTitle(); renderRail();
    return valid[0]?.conversation || null;
  }
  type Active = {bot: string | null; conversation: string};
  async function activeContexts(): Promise<Active[]> {
    const rows = await request('active', {});
    if (!Array.isArray(rows)) throw new Error('Current chats are unavailable.');
    return (rows as Active[]).filter(row => row && (row.bot === null || uuid(row.bot)) && uuid(row.conversation));
  }
  async function activeTarget(id: string) {
    const context = await request('conversation_bot', {conversation: id}) as {bot: string | null};
    const active = (await activeContexts()).find(row => row.bot === context.bot);
    return active?.conversation || id;
  }
  // The computer pane names the agent whose turn Take control would stop.
  setAgentLookup(async id => {
    const context = await request('conversation_bot', {conversation: id}) as {bot: string | null};
    const listed = knownBots.find(item => context.bot ? item.id === context.bot : item.default === true);
    return listed ? {name: listed.name, current: () => listed.id === currentBot} : null;
  });
  let activeRead = false, lastSentAt = 0;
  // The reason for each move the member did not ask for, for the browser console.
  const noteMove = (reason: string, from: string | null, to: string) => console.info('[chat] conversation moved', reason, from, to);
  async function reconcileActive() {
    // Not while the member is choosing another agent. `currentBot` still names the agent
    // they left until the new chat opens, and opening its active conversation then undid the choice.
    if (stopped || !token || !currentBot || !conversation || activeRead || selectingBot || selectedBot !== currentBot) return;
    // A move never takes a draft, or a message the member just sent, away from them.
    if (pending || composer.hasDraft() || Date.now() - lastSentAt < SENT_HOLD_MS) return;
    activeRead = true;
    const attempt = choice, bot = currentBot, owner = conversation;
    const moved = () => stopped || attempt !== choice || bot !== currentBot || owner !== conversation;
    try {
      const active = (await activeContexts()).find(row => row.bot === bot);
      if (moved() || !active || active.conversation === owner) return;
      // `currentBot` still names the previous agent until an opening conversation is read,
      // so the open conversation's own agent decides. This check stays within that agent.
      const target = await activeTarget(owner);
      if (moved() || target === owner) return;
      superseded = true; pending = null; composer.showDraft('');
      noteMove('active-elsewhere', owner, target);
      await open(target);
    } catch (exc) {
      if ((exc as ClientError).signedOut) signedOut();
    } finally { activeRead = false; }
  }
  // The current recorded conversation with this bot (null: any bot), or null.
  const newestWith = (bot: string | null) => recent?.find(item => bot === null || item.bot === bot)?.conversation || null;
  // The newest conversation whose bot the member still has. A plain visit
  // opened the newest one even when its bot was gone, then moved on and
  // said so on every visit (2026-10-11). Without a bot list, the newest.
  const newestLive = () => !knownBots.length ? newestWith(null)
    : recent?.find(item => knownBots.some(known => known.id === item.bot && !known.suspended))?.conversation || null;
  // Remember a bot choice, never a stale conversation pointer or authority.
  const rememberedBot = () => scope ? knownBots.find(bot => bot.id === recall('bot') && !bot.suspended) : undefined;
  const openingContext = () => {
    const bot = rememberedBot();
    return bot ? newestWith(bot.id) : newestLive();
  };
  async function refreshSchedules(attempt: number) {
    const owner = conversation, serial = ++scheduleRead;
    try {
      const items = await request('schedules', {conversation: owner});
      if (attempt !== epoch || stopped || serial !== scheduleRead || !Array.isArray(items)) return;
      routinesView?.update(owner!, items);
    } catch (_) {
      if (attempt === epoch && !stopped && serial === scheduleRead)
        routinesView?.update(owner!, null, 'Routines are temporarily unavailable. Reconnecting…');
    }
  }
  async function refreshBots() {
    const serial = ++botRead;
    let bots: unknown;
    try { bots = await request('bots', {}); } catch (_) { return; }
    if (stopped || serial !== botRead || !Array.isArray(bots)) return;
    // An assistant bot shows only while the shell offers the assistant bots; the edge lists one only then too.
    knownBots = (bots as Bot[]).filter(bot => page.assistantBots || !bot.kind);
    botsLoaded = true;
    if (!knownBots.some(bot => bot.id === selectedBot)) selectedBot = knownBots.find(bot => bot.default)?.id || knownBots[0]?.id || '';
    const section = page.botsSection;
    if (section && !section.classList.contains('drawer')) section.hidden = false;
    renderRail();
    // A rename shows in the header at once, not only once the bot is reopened (GUI sweep).
    const shown = conversationBotAvailable ? knownBots.find(bot => bot.id === currentBot) : undefined;
    if (shown && header.name !== null && shown.name !== header.name) {
      header = {name: shown.name, caption: 'Cloud computer'};
      drawHeader();
    }
    if (conversation) view.update(conversation, lastTurns, pages?.before !== null, botNames(), header.name);
    skillsView?.changed();
    void applyTemplateSkills();
    void makeGettingStarted();
  }
  /* Owner, 2026-11-07: a new member gets a "Getting Started" agent beside Assistant, once. The page
   * claims it first, so two open pages make one agent; a member who deletes it does not get it again. The agent's
   * help guides are selected as any template's are, by applyTemplateSkills. A failed claim or create is not
   * tried again: the member can still make the agent from New agent. */
  let gettingStartedRun = false;
  async function makeGettingStarted() {
    const url = page.gettingStarted?.due ? page.gettingStarted.url : '';
    if (!url || gettingStartedRun || stopped) return;
    gettingStartedRun = true;
    try {
      const response = await fetch(url, {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': page.csrf}, body: '{}'});
      const value = response.ok && !response.redirected ? await response.json() : null;
      if (value?.claimed !== true || stopped) return;
      await request('bot_create', {name: GETTING_STARTED.name, instructions: GETTING_STARTED.instructions,
                                   icon: GETTING_STARTED.icon});
      await refreshBots();
    } catch (_) {
      // Not made: New agent still offers the template.
    }
  }
  function renderRail() {
    // Other panels (the bot panel's Apps view) label items with bot names.
    // ADR 0209 phase 2: an assistant bot's reserved kind, for the page that relays its calls.
    const running = currentBot && lastTurns.some(turn => ['queued', 'admitted', 'canceling'].includes(turn.state as string)) ? [currentBot] : [];
    // `running` also tells the assistant bot relay to look for calls often while an assistant turn runs.
    const detail = {bots: stopped ? [] : knownBots.map(bot => ({id: bot.id, name: bot.name, icon: bot.icon ?? null, ...(bot.kind ? {kind: bot.kind} : {})})),
      current: currentBot, running};
    window.__platformBots = detail;
    window.dispatchEvent(new CustomEvent('platform-bots', {detail}));
    // A title the member chose names the bot's conversation in the list in place of its last line.
    const named = (bot: string) => recent?.find(item => item.bot === bot && item.renamed === true && typeof item.title === 'string')?.title;
    botsView.update({bots: stopped ? [] : knownBots, current: currentBot, running,
      previews: Object.fromEntries(knownBots.map(bot => [bot.id, named(bot.id) || recall('preview.' + bot.id) || ''])), disabled: stopped});
  }
  let choice = 0;
  let selectingBot: string | null = null;
  async function selectBot(id: string) {
    if (stopped || selectingBot === id) return;
    selectingBot = id;
    try { await chooseBot(id); }
    finally { if (selectingBot === id) selectingBot = null; }
  }
  async function chooseBot(id: string) {
    if (id === currentBot && conversation) return;
    superseded = true;
    const attempt = ++choice;
    page.clearFailure(); pending = null;
    selectedBot = id;
    let latest: string | null;
    // A moment of 503 (the host renews its node authority after an agent's model is set, for example)
    // is tried again while this choice stands, instead of ending on "Chat is unavailable".
    const busy = (error: ClientError, tries: number) => error.status === 503 && tries < 5 ? Math.min(2000, 500 * 2 ** tries) : null;
    const going = () => !stopped && attempt === choice;
    try { latest = await retry(() => refreshBotConversations(id), {delay: busy, active: going}); }
    catch (exc) { if (going()) failure((exc as Error).message); return; }
    if (stopped || attempt !== choice) return;
    const saved = latest;
    if (!uuid(saved)) {
      try { const created = await retry(() => request<string>('ensure', {bot: id}), {delay: busy, active: going}); if (stopped || attempt !== choice) return; await open(created); composer.focus(); }
      catch (exc) { if (going()) failure((exc as Error).message); }
      return;
    }
    // The remembered conversation is forgotten only when the host keeps
    // saying it does not have it for a minute. Any other refusal keeps
    // the pointer: while a restarted host is still publishing this login
    // it refuses every read, and forgetting on that refusal replaced the
    // bot's conversation with an empty one on each restart (2026-09-20).
    const result = await openWithRetry(saved, () => attempt === choice);
    if (result === 'missing') {
      forget('missing.' + saved);
      failure('The remembered conversation with this agent is no longer available; a new one was started.');
      try { await open(await request('create', {bot: id})); } catch (again) { failure((again as Error).message); }
    } else if (typeof result === 'object') failure(result.message);
  }
  // Open a conversation, asking again while the host is still publishing this
  // login: it refuses every read for a few seconds after a restart. Not-found
  // counts as missing only after the grace period; other refusals give up
  // after about twenty tries. ``current`` ends the tries when the person has
  // moved on.
  async function openWithRetry(target: string, current: () => boolean): Promise<'opened' | 'missing' | 'stopped' | ClientError> {
    for (let i = 0; !stopped && current(); i++) {
      try { await open(target); return 'opened'; }
      catch (exc) {
        const error = exc as ClientError;
        if (!current()) return 'stopped';
        if (error.signedOut) return error;
        if (error.status === 404 && missingLongEnough(target)) return 'missing';
        if (error.status !== 404 && i >= 20) return error;
        status(error.status === 404 ? 'Opening your saved conversation…'
          : i < 20 ? 'Connecting to your conversations…' : 'Still waiting for chat access…');
        await sleep(1000);
      }
    }
    return 'stopped';
  }
  // A bot check that failed for a moment (not a "not found") is
  // tried again, sooner first; the composer comes back when one succeeds.
  let botRetry: ReturnType<typeof setTimeout> | undefined;
  async function showBot(tries = 0) {
    const owner = conversation, attempt = epoch;
    clearTimeout(botRetry);
    try {
      const bot = await request<{bot?: string | null; id?: string | null; name: string; computer_on_demand?: boolean} | null>('conversation_bot', {conversation: owner});
      if (stopped || attempt !== epoch || !bot) return;
      // The reply names the bot as ``bot`` (its version as ``bot_version``).
      const id = bot.bot || bot.id || null;
      if (tries) { page.clearFailure(); composer.setAvailability({disabled: false}); }
      conversationBotAvailable = true; conversationBotMissing = false;
      computerOnDemand = bot.computer_on_demand === true;
      currentBot = id;
      if (owner && uuid(id)) rememberConversationAgent(owner, id);  // A share from it names its agent.
      if (scope && uuid(id)) remember('bot', id);
      header = {name: bot.name, caption: 'Cloud computer'};
      drawHeader();
      if (id) { selectedBot = id; void refreshBotConversations(id).catch(() => {}); }
      renderRail();
    } catch (exc) {
      if (attempt !== epoch || stopped) return;
      conversationBotAvailable = false; currentBot = null; computerOnDemand = false;
      conversationBotMissing = (exc as ClientError).status === 404;
      header = {name: null, caption: 'Cloud computer'};
      drawHeader(); composer.setAvailability({disabled: true});
      if (conversationBotMissing || (exc as ClientError).signedOut) {
        failure(conversationBotMissing ? unavailableBotMessage : (exc as Error).message);
        return;
      }
      failure('The agent for this conversation could not be checked. Trying again… Your saved history is retained.');
      botRetry = setTimeout(() => {
        if (!stopped && attempt === epoch && conversation === owner) void showBot(tries + 1);
      }, Math.min(30_000, 1000 * 2 ** Math.min(tries, 5)));
    }
  }
  // Runs whose failed turn the page is closing: once each, never twice.
  const closing = new Set<string>();
  /* The turn that a Stop in the composer ends: the newest one that still runs. */
  function runningOf(turns: Turn[]) {
    return [...turns].reverse().find(turn => ['queued', 'admitted', 'canceling'].includes(turn.state as string)
      && turn.outcome === 'incomplete' && uuid(turn.run));
  }
  async function stopRunning() {
    const owner = conversation, turn = runningOf(lastTurns);
    if (stopped || !owner || !turn) return;
    await request('cancel', {run: turn.run});
    const turns = await readHistory(owner);
    if (!stopped && owner === conversation) render(turns);
  }
  function render(read: Turn[] | null) {
    if (!read) return;
    // A stored turn whose admission is still in flight is on its way, so it does not offer Send now.
    const turns = read.map(turn => admitting.has(turn.request as string) ? {...turn, sending: true} : turn);
    lastTurns = turns;
    // The rail's state dot follows whether this conversation has a turn in flight.
    const runningNow = turns.some(turn => ['queued', 'admitted', 'canceling'].includes(turn.state as string));
    if (runningNow !== railRunning) { railRunning = runningNow; renderRail(); }
    setTurnActive(turns.some(turn => ['queued', 'admitted', 'canceling'].includes(turn.state as string)));
    // The composer's Stop follows the turn that runs now.
    const runningTurn = runningOf(turns);
    composer.setAvailability({running: runningTurn ? runningTurn.state as RunningTurn : null});
    history.dataset.conversation = conversation || '';
    for (const turn of turns) {
      if (['retired', 'canceled'].includes(turn.state as string) && turn.outcome === 'incomplete' && uuid(turn.run) && !closing.has(turn.run)) {
        // A failed turn used to wait for a "Close failed turn" click and
        // said "close this turn before continuing"; early users did not
        // know what that meant (2026-09-18). The page closes it as soon
        // as it sees it, and the message says to send the text again.
        const run = turn.run;
        closing.add(run);
        const owner = conversation;
        request('cancel', {run})
          .then(() => readHistory(owner))
          .then(refreshed => { if (!stopped && conversation === owner) render(refreshed); })
          .catch(exc => { closing.delete(run); failure(exc.message); });
      }
    }
    view.update(conversation!, turns, pages?.before !== null, botNames(), header.name);
    const last = turns[turns.length - 1];
    // The header's run strip names the latest run.
    const latest = last as ChatTurn | undefined;
    document.dispatchEvent(new CustomEvent<RunStripDetail>(RUN_STRIP_EVENT, {detail: latest && uuid(latest.run) ? {run: latest.run!,
      state: latest.state === 'canceling' && latest.outcome === 'incomplete' ? 'canceling' : turnState(latest),
      started_at: latest.started_at, finished_at: latest.finished_at,
      calls: (latest.actions || []).filter(action => action.type === 'tool_call').length} : null}));
    // The status pills show what the running turn is reaching (browser, computer, connectors).
    document.dispatchEvent(new CustomEvent(ACTIVITY_EVENT, {detail: last && running(last as Parameters<typeof running>[0])
      ? turnActivity((last as {actions?: {name?: unknown; type?: unknown; origin?: unknown}[]}).actions) : []}));
    if (last && currentBot) {
      const line = ((last.chunks as string[]).join('').trim() || (last.text as string) || '').replace(/\*\*|^#+ |\n#+ /g, ' ').replace(/\s+/g, ' ').trim().slice(0, 90);
      if (line) { remember('preview.' + currentBot, line); renderRail(); }
    }
  }
  async function watch(attempt: number) {
    // Consecutive attempts that delivered nothing. A refused or failing
    // stream used to retry every 1.5 s forever, re-authorizing each time
    //; it now backs off to 30 s, and a sustained not-found ends it.
    let failures = 0;
    while (!stopped && attempt === epoch) {
      stream = new AbortController();
      // ADR 0178: with a room or activity pane open, the window's one stream
      // carries them beside the conversation; without one, the page stream.
      const subscribed = [...windowSubscriptions.entries()];
      const windowed = subscribed.length > 0;
      let delivered = false;
      try {
        const response = await fetch(windowed ? '/chat/api/window_stream' : '/chat/api/stream_page', {method: 'POST', credentials: 'same-origin', signal: stream.signal,
          headers: {'Content-Type': 'application/json', 'X-CSRFToken': token, 'X-Client-Version': clientVersion},
          body: JSON.stringify(windowed ? {subscriptions: [{conversation, limit: 50, ...(resumeToken ? {since: resumeToken} : {})},
            ...subscribed.map(([, item]) => item.subscription)]}
            : {conversation, limit: 50, ...(resumeToken ? {since: resumeToken} : {})})});
        if (windowed && (response.status === 404 || response.status === 400)) {
          // The batch does not identify its refused subscription. Existing reads
          // isolate it without ending healthy siblings or opening extra streams.
          let removed = false;
          for (const [key, item] of subscribed) {
            try {
              await request(key === 'activity' ? 'activity_state' : 'room_history', key === 'activity' ? {} : item.subscription);
            } catch (exc) {
              if (stopped || attempt !== epoch) return;
              const error = exc as ClientError;
              if (error.signedOut || ![400, 404].includes(error.status || 0)) throw error;
              if (windowSubscriptions.get(key) !== item) continue;
              windowSubscriptions.delete(key); removed = true;
              item.end(new Error('This pane is unavailable for your sign-in.'));
            }
            if (stopped || attempt !== epoch) return;
          }
          if (removed) { resubscribing = false; continue; }
          // No pane read explained the refusal: retain them and use the ordinary
          // conversation publication grace and reconnect backoff below.
        }
        if (response.status === 403) {
          await authorize();
          await sleep(1000);
          continue;
        }
        if (response.status === 503) {
          // The edge has no room for another stream right now: capacity,
          // not authority. Wait a while, longer each time, and try again
          // without asking the control plane to re-authorize.
          status('Waiting for a free connection…');
          await sleep(3000 + Math.random() * 4000);
          continue;
        }
        if (!response.ok) {
          // The host no longer serves this conversation to this sign-in:
          // a sign-in that has ended (suspension, sign-out elsewhere)
          // is told so now by re-authorizing, not on the next send.
          await authorize();
          if (stopped || attempt !== epoch) return;
          if (response.status === 404 && conversation) {
            const previous = conversation, selected = choice, navigation = followed;
            const target = await activeTarget(previous).catch((exc: ClientError) => {
              if (exc.signedOut) throw exc;
              return previous;
            });
            if (stopped || attempt !== epoch || selected !== choice || navigation !== followed) return;
            if (target !== previous) {
              // A reset elsewhere retires this context. Follow the same bot's
              // authorized current context, as a fresh linked visit does.
              superseded = true; pending = null; composer.showDraft('');
              noteMove('stream-retired', previous, target);
              const current = () => selected === choice && navigation === followed
                && [previous, target].includes(linkedConversation() || '');
              const result = await openWithRetry(target, current);
              if (result === 'missing') failure('This conversation is no longer available. Choose another conversation or start a new one.');
              else if (typeof result === 'object') {
                if (result.signedOut) signedOut(); else failure(result.message);
              }
              return;
            }
          }
          if (response.status === 404 && conversation && missingLongEnough(conversation)) {
            // The same grace as a saved link: a restarted host answers
            // not-found while it republishes this login.
            status('Unavailable');
            failure('This conversation is no longer available. Choose another conversation or start a new one.');
            return;
          }
          throw new Error('Unable to reopen the conversation.');
        }
        if (conversation) forget('missing.' + conversation);
        const reader = response.body!.getReader(), decoder = new TextDecoder(); let buffer = '';
        let received = false;
        while (attempt === epoch && !stopped) {
          const {done, value} = await reader.read();
          if (done) {
            // A stream the host closed without a byte is a sign-in it
            // stopped honouring; ask, so an idle tab learns it too.
            if (!received) await authorize();
            break;
          }
          received = delivered = true;
          failures = 0;
          lastStreamByteAt = Date.now();
          noteFeed(lastStreamByteAt);
          buffer += decoder.decode(value, {stream: true});
          if (buffer.length > 2 * 1024 * 1024) throw new Error('Conversation is too large to display.');
          let end;
          let ended = false;
          while ((end = buffer.indexOf('\n\n')) >= 0) {
            const event = buffer.slice(0, end); buffer = buffer.slice(end + 2);
            if (event === ': push' || event === ': poll') notePush(event === ': push' ? 'push' : 'poll');
            else if (event === ': changed') noteChanged();
            else if (event === ': push account' || event === ': poll account') noteAccountPush(event === ': push account');
            else if (event.startsWith(': account ')) { const [topic, scope] = event.slice(10).split(' '); noteAccount(topic, scope); }
            else if (event.startsWith(': since ')) {
              const parts = event.slice(8).split(' ');
              if (windowed ? parts.length === 2 && parts[0] === 'conversation:' + conversation : parts.length === 1)
                resumeToken = parts[parts.length - 1];
            } else if (event.startsWith('data: ')) {
              if (attempt !== epoch || stopped) return;
              let data = JSON.parse(event.slice(6));
              if (windowed) {
                if (data.key !== 'conversation:' + conversation) {
                  const item = windowSubscriptions.get(data.key);
                  if (item && data.ended) { windowSubscriptions.delete(data.key); item.end(); }
                  else if (item) item.data(data.data);
                  continue;
                }
                // The conversation's own subscription ended: reopen, as a closed page stream does.
                if (data.ended) { ended = true; break; }
                data = data.data;
              }
              const turns = await acceptPage(data);
              if (attempt !== epoch || stopped) return;
              render(turns); status('Up to date');
              const signature = outcomes(turns);
              if (signature !== scheduleSignature) { scheduleSignature = signature; void refreshSchedules(attempt); }
            }
          }
          if (ended) { stream.abort(); break; }
        }
      } catch (exc) {
        if (resubscribing) { resubscribing = false; continue; }
        const error = exc as ClientError;
        if (error.signedOut) { status('Signed out'); failure(error.message); return; }
        if (attempt !== epoch || stopped) return;
        // A proxy drops a long stream now and then, and a
        // reconnect with resumeToken is cheap; only a stream that fails again is news.
        if (!delivered || failures > 0) {
          if (error.name !== 'AbortError') requestServiceProbe();
          status('Connection interrupted. Reconnecting…');
        }
      }
      notePush('closed');
      failures = Math.min(failures + 1, 16);
      await sleep(failures <= 1 ? 1500 : Math.min(30_000, 1500 * 2 ** (failures - 1)) * (0.75 + Math.random() / 2));
    }
  }
  async function reconcileVisibleTurn(force = false) {
    if (stopped || document.hidden || !conversation || reconciling ||
        !lastTurns.some(turn => ['queued', 'admitted', 'canceling'].includes(turn.state as string))) return;
    const now = Date.now();
    if (!force && now - lastStreamByteAt < 12_000 && now - lastHistoryAt < 45_000) return;
    const owner = conversation, attempt = epoch;
    reconciling = true;
    // The 45-second history refresh does not mean the live stream stalled.
    // Replace only a stream that stopped sending bytes; its planned restart is silent.
    if (!force && now - lastStreamByteAt >= 12_000) {
      lastStreamByteAt = now;
      if (stream && !stream.signal.aborted) { resubscribing = true; stream.abort(); }
    }
    try {
      const turns = await readHistory(owner);
      if (!stopped && attempt === epoch && conversation === owner) {
        render(turns);
        status('Up to date');
      }
    } catch (exc) {
      if ((exc as ClientError).signedOut) signedOut();
    } finally { reconciling = false; }
  }
  async function open(id: string) {
    const attempt = ++epoch; stream?.abort(); leaveSubmission();
    // ADR 0305: a reply of the conversation the member leaves is not read on.
    if (conversation !== id) { stopReading(); forgetRunningReplies(); }
    // A file stays with the conversation it was attached in, also when the member moves to another agent.
    if (conversation && conversation !== id) composer.clearFiles();
    conversationBotAvailable = false; conversationBotMissing = false;
    conversation = id; resumeToken = '';
    composer.showDraft(drafts.get(id)?.text || '', drafts.get(id)?.spoken);
    computerStart.reset();
    showTitle();
    lastStreamByteAt = Date.now(); lastHistoryAt = Date.now();
    routinesView?.update(id, null);
    skillsView?.update(id, null);
    history.dataset.conversation = id;
    composer.setAvailability({disabled: true});
    view.clear();
    pages = new PageHistory(before => {
      if (stopped || conversation !== id) throw new DOMException('Conversation changed.', 'AbortError');
      return request('history_page', {conversation: id, before, limit: 50});
    });
    lastTurns = [];
    // The drawer and tab parts of the route stay (ADR 0084 standalone entry).
    routed = id;
    noteTab('opened', id);
    // The timeline's moment belongs to the conversation it was set in (ADR 0178).
    const route = parseRoute(location.hash);
    location.hash = formatRoute({...route, conversation: id, at: route.conversation === id ? route.at : null});
    page.conversationLink(id);
    let turns;
    try { turns = await readHistory(conversation); }
    catch (exc) {
      // A read superseded by a later open reports nothing: its failure
      // would land on the page after the conversation had opened.
      if (attempt !== epoch || stopped) return;
      // Nothing is open: a later check for "something else opened" must not
      // mistake this unread conversation for one.
      conversation = null;
      showTitle();
      throw exc;
    }
    if (attempt !== epoch || stopped) return;
    forget('missing.' + id);
    // The conversation is open: an earlier try's failure line (a read
    // refused while the login was still being published) no longer holds.
    page.clearFailure();
    // The bot first, so the rail's preview of these turns is filed under
    // the conversation's bot, not the one chosen before (both showed the
    // same line, 2026-09-21).
    await showBot();
    if (attempt !== epoch || stopped) return;
    render(turns); scheduleSignature = outcomes(turns); refreshSchedules(attempt); refreshSkills(attempt);
    composer.setAvailability({disabled: !conversationBotAvailable});
    watch(attempt);
  }
  async function newConversation() {
    return resetBotContext(selectedBot || currentBot || '');
  }
  async function resetBotContext(botId: string) {
    // The page clears the draft when the new conversation opens, so nothing can be typed until then.
    composer.setAvailability({canCreate: false, disabled: true}); page.clearFailure();
    superseded = true;
    try {
      pending = null;
      // A reset names the conversation it replaces so its attached skills carry
      // over (ADR 0122, 2026-10-02); the host copies only the same owner's
      // conversation with the same bot.
      const previous = !botId || botId === currentBot ? conversation
        : await refreshBotConversations(botId).catch(() => null);
      if (botId) selectedBot = botId;
      const body = {...(botId ? {bot: botId} : {}), ...(previous && uuid(previous) ? {previous} : {})};
      await open(await request('create', body)); composer.focus();
      if (currentBot) remember('preview.' + currentBot, '');
      renderRail();
    }
    catch (exc) { failure((exc as Error).message); composer.setAvailability({disabled: !conversationBotAvailable}); }
    finally { composer.setAvailability({canCreate: !stopped}); }
  }
  async function submitText(text: string, files: File[] = [], spoken = false): Promise<boolean> {
    if (stopped || !conversation || !conversationBotAvailable) return false;
    await templateSkillsReady();
    if (stopped || !conversation || !conversationBotAvailable) return false;
    lastSentAt = Date.now();
    page.clearFailure();
    // ADR 0141: each file goes to the edge's spool first; the message carries
    // only the records' identifiers. A retry with the same text keeps them.
    let attachments = retried;
    retried = undefined;
    if (files.length) {
      const key = files.map(file => file.name + ':' + file.size).join('|');
      if (pending && pending.text === text && pending.conversation === conversation && pendingFilesKey === key) {
        attachments = pending.attachments;
      } else {
        try {
          attachments = [...(attachments || [])];
          for (const file of files) {
            status(`Uploading ${file.name}…`);
            // A restart of the host ends the page's chat token; ordinary
            // requests renew it and retry, so an upload does too (2026-10-10).
            let uploaded: {id: string};
            try { uploaded = await upload<{id: string}>('/chat/attachments', token, file); }
            catch (exc) {
              if ((exc as ClientError).status !== 403) throw exc;
              await authorize();
              uploaded = await upload<{id: string}>('/chat/attachments', token, file);
            }
            attachments.push(uploaded.id);
          }
        } catch (exc) {
          const error = exc as ClientError;
          if (error.signedOut) { signedOut(); return false; }
          if (error.status === 403) { await authorize(); }
          failure(error.message); return false;
        }
        pending = null; pendingFilesKey = key;
      }
    }
    if (!pending || pending.text !== text || pending.conversation !== conversation)
      pending = {conversation, request: crypto.randomUUID(), text, ...(attachments?.length ? {attachments} : {}),
        ...(spoken ? {spoken: true as const} : {})};
    const submission = pending, attempt = epoch;
    try {
      // Queue cancellation can precede closure of encrypted history.
      // Close only ended turns through the existing authenticated API.
      // If closure fails, retain the input and do not queue another turn.
      for (const turn of lastTurns) {
        if (['retired', 'canceled'].includes(turn.state as string) && turn.outcome === 'incomplete' && uuid(turn.run)) {
          await request('cancel', {run: turn.run});
          if (attempt !== epoch || stopped) return false;
        }
      }
      if (!await submit(submission, attempt) || attempt !== epoch || stopped) return false;
      pending = null;
      // An extension's page reads that had stopped after failures try once more.
      for (const entry of useSlot('page.read')) entry.hook?.({sent: true});
      void refreshConversations();  // this conversation now leads the list
      // Submission is complete at the durable queue acknowledgement. A slow
      // history read must not keep the shared composer busy after a bot switch.
      // The captured page and epoch still exclude replies for an older chat.
      void readHistory(submission.conversation).then(turns => {
        if (attempt === epoch && !stopped) render(turns);
      }).catch(() => {
        if (attempt === epoch && !stopped) status('Message saved. Reconnecting to history…');
      });
      return attempt === epoch && !stopped;
    } catch (exc) {
      if (attempt === epoch && !stopped && (exc as ClientError).status === 404) {
        await showBot();
        if (attempt !== epoch || stopped || !conversationBotAvailable) return false;
      }
      if (attempt === epoch && !stopped) failure((exc as Error).message + ' Send the same text again to retry this turn safely.');
      return false;
    }
  }
  // Open the member's newest conversation with a bot they still have, or the
  // default bot's, in place of ``dead``. False when nothing else could open.
  // A bot or room the person chose meanwhile wins: the move came seconds after
  // a slow load and replaced their first click (2026-10-11).
  async function openLive(dead: string) {
    const attempt = epoch, chosen = choice;
    const movedOn = () => stopped || attempt !== epoch || chosen !== choice || conversation !== dead || roomOpen();
    if (roomOpen()) return false;
    await Promise.all([refreshBots(), refreshConversations()]);
    if (movedOn() || !knownBots.length) return false;
    const usable = (bot: string | null) => knownBots.some(item => item.id === bot && !item.suspended);
    let target = recent?.find(item => item.conversation !== dead && usable(item.bot))?.conversation || null;
    // With every bot suspended, "ensure" opened a suspended one.
    const live = knownBots.find(item => item.default && !item.suspended) || knownBots.find(item => !item.suspended);
    if (!target && !live) { failure(NO_LIVE_BOT); return false; }
    try {
      if (!target) target = await request('ensure', {bot: live!.id}) as string;
      if (movedOn() || !uuid(target) || target === dead) return false;
    } catch { return false; }
    try {
      noteMove('agent-gone', dead, target);
      await open(target);
      return conversationBotAvailable;
    } catch {
      // The failed open had already cleared the page: say so and
      // say what to do, rather than leave it blank.
      if (!stopped && conversation === null && !roomOpen()) { failure(OPEN_FAILED); status('Unavailable'); }
      return false;
    }
  }
  // A room closed over the chat (ADR 0133): redraw this conversation's header,
  // which the room replaced, and leave a conversation whose bot is gone.
  // Stop in the header's run strip cancels the open conversation's running turn.
  document.addEventListener(RUN_STOP_EVENT, () => {
    const owner = conversation, last = lastTurns[lastTurns.length - 1];
    if (stopped || !owner || !last || !uuid(last.run) || !['queued', 'admitted'].includes(last.state as string)) return;
    void request('cancel', {run: last.run}).then(() => readHistory(owner))
      .then(turns => { if (!stopped && owner === conversation) render(turns); })
      .catch(exc => failure(exc.message));
  });
  // An assistant's rail entry opens its bot, which has no row in the list.
  window.addEventListener('platform:choose-bot', event => {
    const bot = (event as CustomEvent<string>).detail;
    if (!stopped && knownBots.some(item => item.id === bot)) void selectBot(bot);
  });
  // An own app's card hands its text to that app's agent; Send starts the turn, Edit only fills the box.
  window.addEventListener('platform:app-ask', event => {
    const {bot, text, send} = (event as CustomEvent<{bot: string; text: string; send: boolean}>).detail || {} as never;
    if (stopped || typeof text !== 'string' || !knownBots.some(item => item.id === bot)) return;
    void (async () => {
      await selectBot(bot);
      if (stopped || currentBot !== bot) return;
      if (send) await composer.submit(text);
      else { composer.setDraft(text); composer.focus(); }
    })();
  });
  window.addEventListener('platform-room-closed', () => {
    if (stopped) return;
    drawHeader();
    if (conversation && conversationBotMissing && token) {
      const dead = conversation;
      void openLive(dead).then(opened => { if (opened) failure(DEAD_BOT_NOTICE); });
    }
  });
  async function start() {
    composer.setAvailability({canCreate: false});
    try {
      await authorize();
      // The rail does not wait for a conversation: a saved one still being
      // retried left it empty (2026-09-25).
      const botsRead = refreshBots();
      // ADR 0106: a remembered bot still opens its current server context.
      await refreshConversations();
      let id = linkedConversation();
      let acceptedLink = id;
      // A conversation this tab opened itself is not a followed link, unless
      // it was one when the tab first opened it.
      const followedLink = uuid(id) && (tabNote('followed') === id || tabNote('opened') !== id);
      if (followedLink) noteTab('followed', id!);
      if (uuid(id)) {
        try {
          const target = await activeTarget(id);
          if (target !== id) id = target;
        } catch { /* Publication may still be settling; the normal retry path handles it. */ }
      }
      // A browser pointer is only a recovery fallback after the server confirms
      // the list is empty. A fresh conversation on every root visit
      // left the default bot with an empty remembered chat (2026-09-21).
      if (!uuid(id) && recent !== null) {
        await botsRead;
        if (!(scope && uuid(recall('bot')) && !botsLoaded)) id = openingContext();
      }
      let notice = '';
      // Enrollment is asynchronously published; retry only read/create,
      // never create a second user turn following an uncertain submit.
      for (let i = 0; !stopped; i++) {
        // Eligibility may still be pending on the first tries; the bots
        // list is read once the conversation itself has opened.
        // A link followed while these tries run (the hash changed and
        // hashchange opened it) wins over creating: without this, the
        // create that finally succeeded replaced the saved conversation
        // with an empty new one (2 of 10 restarts, 2026-09-16).
        if (superseded) return;
        const linked = linkedConversation();
        if (uuid(linked) && linked !== acceptedLink) {
          acceptedLink = linked;
          try { id = await activeTarget(linked); }
          catch { id = linked; }
        }
        if (!uuid(id) && conversation) return;
        if (i > 0 && i % 5 === 0 && !knownBots.length) void refreshBots();
        try {
          if (!uuid(id) && scope && uuid(recall('bot')) && !botsLoaded) {
            await refreshBots();
            if (superseded || stopped || conversation) return;
            if (!botsLoaded) throw new Error('Agent choices are temporarily unavailable.');
          }
          // After a restart the authenticated list may answer 403 until the
          // member is published. Never race a successful create against that
          // unavailable list: it can strand this client in a blank chat while
          // another client opens the member's saved history.
          if (!uuid(id) && recent === null) {
            await refreshConversations();
            if (stopped || superseded || conversation) return;
            if (recent !== null) { await botsRead; if (stopped || superseded || conversation) return; id = openingContext(); }
            else {
              if (i >= 120) {
                status('Unavailable');
                failure('Chat history did not become available. Reload this page to try again.');
                return;
              }
              status(i < 20 ? 'Connecting to your conversations…' : 'Still waiting for chat access…');
              if (i > 0 && i % 20 === 0) await authorize();
              await sleep(1000);
              continue;
            }
          }
          let target = id;
          const preferred = !uuid(target) ? rememberedBot() : undefined;
          if (preferred) {
            // The general list is bounded; this bot's context may be outside it.
            target = await refreshBotConversations(preferred.id);
            if (stopped || superseded || conversation) return;
          }
          if (!uuid(target) && knownBots.length && knownBots.every(item => item.suspended)) {
            // Never start a conversation with a suspended bot.
            status('Unavailable'); failure(NO_LIVE_BOT); return;
          }
          if (!uuid(target)) {
            target = await request('ensure', preferred ? {bot: preferred.id} : {});
            if (stopped || superseded || conversation) return;  // a choice opened meanwhile
          }
          await open(target!);
          // A reload keeps the address's conversation. When its bot has since
          // been deleted, unshared or left, opening it stranded the page on
          // "This bot is unavailable" (2026-10-11): open a live one instead.
          // A link the person followed still opens its history read-only,
          // on every reload of this tab too.
          if (conversationBotMissing && !superseded && conversation === target && !followedLink
              && await openLive(target!)) notice = DEAD_BOT_NOTICE;
          if (notice && !stopped) failure(notice); refreshBots(); return;
        }
        catch (exc) {
          const error = exc as ClientError;
          // A background refresh may have ended the login while this reply was pending.
          if (superseded || stopped) return;
          if (uuid(id) && error.status === 404 && missingLongEnough(id)) {
            // A saved link from before a restart names a conversation
            // this host never had. Say so, drop it, and start a new one
            // rather than leaving the page on a dead link. Not before a
            // minute: while the host is still publishing this login the
            // edge answers a read with the same not-found it gives a
            // foreign object, and a saved conversation looked lost on
            // a world that had it (the cited-answer runs, 2026-09-15).
            forget('missing.' + id);
            const dead = id;
            if (recent) recent = recent.filter(item => item.conversation !== dead);
            id = newestLive();
            // Said once the replacement has opened: opening clears the failure line.
            notice = id ? 'The saved conversation in this link is not available to this account; your latest conversation was opened.'
              : 'The saved conversation in this link is no longer available; a new conversation was started.';
            window.history.replaceState(null, '', location.pathname + location.search);
            continue;
          }
          if (i >= 120) {
            status('Unavailable');
            failure(!botsLoaded ? 'Agent choices did not become available. Reload this page to try again.'
              : 'Chat access did not become available. Reload this page to try again.');
            return;
          }
          status(error.status === 404 && uuid(id) ? 'Opening your saved conversation…'
            : i < 20 ? 'Connecting to your conversations…' : 'Still waiting for chat access…');
          if (i > 0 && i % 20 === 0) await authorize();
          await sleep(1000);
        }
      }
    } catch (exc) {
      if (stopped) return;
      failure((exc as Error).message); status('Unavailable');
    }
    finally { composer.setAvailability({canCreate: !stopped && !!token}); }
  }
  let followed = 0;
  window.addEventListener('hashchange', () => {
    const id = linkedConversation();
    if (token && uuid(id) && id !== conversation && id !== routed) {
      superseded = true; pending = null; composer.showDraft(''); page.clearFailure();
      noteTab('followed', id);
      noteMove('link', conversation, id);
      // A link followed while the host is still publishing this login (an
      // alert's link, a shared link) is asked again like the
      // start-up open, instead of failing on the first refusal. It
      // stops when another link is followed or another conversation opens.
      const navigation = ++followed;
      const current = () => navigation === followed && !stopped && (conversation === id || linkedConversation() === id);
      void (async () => {
        let target = id;
        try { target = await activeTarget(id); } catch { /* open the linked conversation itself */ }
        if (!current()) return;
        const result = await openWithRetry(target, current);
        if (result === 'missing') failure('This conversation is not available to this account.');
        else if (typeof result === 'object') failure(result.message);
      })();
    }
  });
  // A tab switch fires both visibilitychange and focus: one refresh serves both.
  let visibleRefreshAt = 0;
  const refreshVisibleHistory = () => {
    if (stopped || !token || document.hidden) return;
    const now = Date.now();
    if (now - visibleRefreshAt < 1000) return;
    visibleRefreshAt = now;
    void refreshConversations();
    void reconcileActive();
    if (currentBot) void refreshBotConversations(currentBot).catch(() => {});
    // The Skills Hub opens in a separate browser. Read the bot's selection
    // when the person returns; the conversation itself need not change.
    if (currentBot && knownBots.some(item => item.id === currentBot && !item.shared))
      void refreshSelectedSkills(epoch, currentBot, skillRead);
    void reconcileVisibleTurn(true);
  };
  window.addEventListener('focus', refreshVisibleHistory);
  document.addEventListener('visibilitychange', refreshVisibleHistory);
  // The active conversation is asked on focus and visibility above; the
  // timer only catches a change made elsewhere while this tab stays in
  // front. It asks every 30 s while the person uses this tab, then backs
  // off to 1, 2 and 4 minutes while the tab sits untouched.
  let recoveryTicks = 0, activeGap = 6, lastInput = Date.now();
  const touched = () => {
    lastInput = Date.now();
    if (activeGap > 6) { activeGap = 6; recoveryTicks = Math.min(recoveryTicks, 6); }
  };
  window.addEventListener('keydown', touched, {passive: true});
  window.addEventListener('pointerdown', touched, {passive: true});
  const recoveryTimer = window.setInterval(() => {
    void reconcileVisibleTurn();
    if (document.hidden || ++recoveryTicks < activeGap) return;
    recoveryTicks = 0;
    if (Date.now() - lastInput > 60_000) activeGap = Math.min(activeGap * 2, 48);
    void reconcileActive();
  }, 5000);
  const authorize = singleFlight(async () => {
    try {
      // Publication can lag sign-in by a minute. The server still grants access.
      // ADR 0071: the browser's zone anchors the bot's clock and the person's schedules.
      let zone = '';
      try { zone = Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (_) { zone = ''; }
      const result = await retry(() => post<{csrf: string; scope?: string}>('/chat/authorize', page.csrf, {authorization: true, body: zone ? {timezone: zone} : {}}), {
        active: () => !stopped,
        delay: (error, attempts) => {
          if ((error.status || 0) >= 500 && attempts < 20) {
            status('Waiting for chat access…');
            return 3000;
          }
          return null;
        },
      });
      if (!stopped) { token = result.csrf; adoptScope(result.scope); }
    } catch (exc) {
      const error = exc as ClientError;
      if (error.signedOut) { signedOut(); throw error; }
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
  // ADR 0178: a pane follows a room or the activity view in the window's one stream.
  // The promise ends when the subscription ends; an aborted signal removes it.
  window.platformWindowSubscribe = (key: string, subscription: object, onData: (value: unknown) => void, signal: AbortSignal) =>
    new Promise<void>((resolve, reject) => {
      // A pane may open before the conversation does: the stream that opens with it carries the pane.
      if (stopped) { reject(new Error('Chat access is unavailable.')); return; }
      if (signal.aborted) { resolve(); return; }
      windowSubscriptions.get(key)?.end();
      windowSubscriptions.set(key, {subscription, data: onData, end: error => error ? reject(error) : resolve()});
      signal.addEventListener('abort', () => {
        if (windowSubscriptions.get(key)?.data !== onData) return;
        windowSubscriptions.delete(key); resubscribe(); resolve();
      }, {once: true});
      resubscribe();
    });
  // ADR 0178: the company activity view's one stream; it ends after two minutes or on a lost standing.
  window.platformActivityStream = async (onData: (value: unknown) => void, signal: AbortSignal) => {
    if (stopped) throw new Error('Chat access is unavailable.');
    if (!token) await authorize();
    const open = () => fetch('/chat/api/activity_stream', {method: 'POST', credentials: 'same-origin', signal,
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': token, 'X-Client-Version': clientVersion}, body: '{}'});
    let response = await open();
    // A refused token is renewed once.
    if (response.status === 403) { await authorize(); response = await open(); }
    if (!response.ok || !response.body) throw Object.assign(new Error('Activity is unavailable.'), {status: response.status});
    const reader = response.body.getReader(), decoder = new TextDecoder();
    let buffer = '';
    while (true) {
      const {done, value} = await reader.read();
      if (done) return;
      buffer += decoder.decode(value, {stream: true});
      let at;
      while ((at = buffer.indexOf('\n\n')) >= 0) {
        const event = buffer.slice(0, at); buffer = buffer.slice(at + 2);
        if (event.startsWith('data: ')) onData(JSON.parse(event.slice(6)));
      }
    }
  };
  // ADR 0209 phase 2: the run owner's page relays its assistant bots' answered calls through the chat
  // edge. Only while the shell offers the assistant bots, and only these three actions; the content
  // service checks the owner, the signature, and the state of each call. Application guards.
  if (page.assistantBots) window.platformAssistantRelay = async (action: string, values: unknown) => {
    if (!['assistant_calls', 'assistant_result', 'assistant_unavailable'].includes(action) || stopped)
      throw new Error('Assistant relay is unavailable.');
    if (!token) await authorize();
    return request<Record<string, unknown>>(action, values);
  };
  setPageReader(async (action: string, values: unknown, signal?: AbortSignal) => {
    // docs/editions.md: an extension adds its own reads (`page.read`); the open edition has its own reads only.
    if (![...OPEN_READS, ...pageReads('actions')].includes(action) || stopped) throw new Error(slotText('page.read-refusal', 'This page read is unavailable.'));
    const activityRead = action === 'activity_state';
    if (!token) {
      if (activityRead) await waitForActivityAuthorization(signal);
      else await authorize();
    }
    // Activity history owns a cancellable metadata read; other actions keep their effect semantics.
    if (activityRead) return request(action, values, true, signal);
    if (!pageReads('retried').includes(action)) return request(action, values);
    // Authorization acknowledges enrollment before the edge has its published
    // authority. Refresh once, then let publication catch up without repeatedly
    // reenrolling. This closed action list contains reads only.
    let refreshed = false;
    return retry(async () => {
      try { return await request(action, values, !refreshed); }
      catch (error) {
        if ((error as ClientError).status === 403) refreshed = true;
        throw error;
      }
    }, {active: () => !stopped,
      delay: (error, attempts) => !error.signedOut && [403, 503].includes(error.status || 0) && attempts < 11 ? 1000 : null});
  });
  // ADR 0145: one shown or attached file, as opaque bytes and the host's type.
  window.platformFileRead = async (values: unknown, progress?: (received: number, total: number | null) => void) => {
    if (stopped) throw new Error('Files are unavailable.');
    if (!token) await authorize();
    const response = await fetch('/chat/files', {method: 'POST', credentials: 'same-origin', signal: AbortSignal.timeout(5 * 60_000),
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': token, 'X-Client-Version': clientVersion},
      body: JSON.stringify(values)});
    if (response.redirected || response.status === 401) throw Object.assign(new Error('Your sign-in has expired. Sign in again to download.'), {signedOut: true});
    if (!response.ok) throw new Error(response.status === 404 ? 'This file is no longer available.'
      : response.status === 403 ? 'File access was refused. Reload this page or sign in again.' : 'The file could not be loaded. Check your connection and try again.');
    let data: ArrayBuffer;
    if (progress && response.body) {
      const reader = response.body.getReader(), chunks: Uint8Array[] = [];
      const length = Number(response.headers.get('Content-Length'));
      const total = Number.isSafeInteger(length) && length > 0 ? length : null;
      let received = 0, lastProgress = 0;
      try {
        for (;;) {
          const part = await reader.read(); if (part.done) break;
          chunks.push(part.value); received += part.value.byteLength;
          if (performance.now() - lastProgress >= 1000) {
            progress(received, total && received <= total ? total : null);
            lastProgress = performance.now();
          }
        }
        progress(received, total && received <= total ? total : null);
      } finally { reader.releaseLock(); }
      const bytes = new Uint8Array(received); let offset = 0;
      for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
      data = bytes.buffer;
    } else data = await response.arrayBuffer();
    return {data, type: response.headers.get('X-File-Type') || 'application/octet-stream',
            name: decodeURIComponent(response.headers.get('X-File-Name') || 'file')};
  };
  // ADR 0305 slice 2: the company voice's audio of one part of a reply, read by the chat edge from this member's own
  // conversation. The edge answers the number of parts beside the audio, and a plain sentence when it refuses.
  window.platformSpeechRead = async (values: {conversation: string; message: string; part: number; stream?: boolean; voice?: string}, signal?: AbortSignal) => {
    if (stopped) throw new Error('Listen is unavailable. Reload this page.');
    if (!token) await authorize();
    const response = await fetch('/chat/speech', {method: 'POST', credentials: 'same-origin', signal,
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': token, 'X-Client-Version': clientVersion},
      body: JSON.stringify(values)});
    if (response.ok) return {
      audio: await response.blob(),
      parts: Number(response.headers.get('X-Speech-Parts')) || 1,
      final: response.headers.get('X-Speech-Final') === '1',
    };
    const body = await response.json().catch(() => ({}));
    throw Object.assign(new Error(typeof body.error === 'string' ? body.error
      : response.status === 404 ? 'This reply cannot be read aloud now.' : 'The reply could not be read aloud. Try again.'),
      {status: response.status});
  };
  // ADR 0202: the commands whose controls this controller owns. Each calls the
  // function its control calls; the chat edge checks every request as before.
  const usable = () => !stopped && !!conversation && conversationBotAvailable && !roomOpen();
  setCommandHandler('stop', () => {
    const last = lastTurns[lastTurns.length - 1];
    if (!usable() || !last || !uuid(last.run) || !['queued', 'admitted'].includes(last.state as string))
      throw new CommandRefused('Nothing is running in this conversation.');
    document.dispatchEvent(new CustomEvent(RUN_STOP_EVENT));
    return 'Stopping the reply.';
  });
  setCommandHandler('retry', async () => {
    const last = lastTurns[lastTurns.length - 1] as ChatTurn | undefined;
    if (!usable() || !last) throw new CommandRefused('There is no message to retry.');
    // The same text the turn's Continue or Retry control sends, through the same unparsed path.
    const text = paused(last) ? CONTINUE_TEXT : failed(last) && last.text ? last.text : '';
    if (!text) throw new CommandRefused('Retry works after a reply fails or stops.');
    if (!await composer.submit(text)) throw new CommandRefused('The message was not sent again. Try again in a moment.');
    return paused(last) ? 'Continuing the reply.' : 'The last message was sent again.';
  });
  // An internal issue, as Hermes `/skills search|install|uninstall`: the Skills Hub list for search and names,
  // the owner-checked chat actions for the change. A personal or hub skill stays in the Skills tab.
  type CatalogSkill = {scope: 'platform' | 'company'; id: string; revision: number; hub?: boolean; name: string; description: string};
  async function catalogSkills(query: string, browse = false): Promise<CatalogSkill[]> {
    const response = await fetch('/skills/catalog.json?q=' + encodeURIComponent(query) + (browse ? '&browse=1' : ''), {credentials: 'same-origin'});
    const value = response.ok ? await response.json().catch(() => null) : null;
    if (!Array.isArray(value?.skills)) throw new CommandRefused('Skills Hub is unavailable. Try again later.');
    return value.skills as CatalogSkill[];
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
    const result = await request('bot_skill_catalog_select', {bot, scope: skill.scope, catalog_id: skill.id,
      revision: skill.revision, ...(replace ? {replace: true} : {})}) as {refused?: string} | null;
    return {skill, refused: typeof result?.refused === 'string' ? result.refused : ''};
  }
  /* Owner decision, option A: the member's own agent whose instructions still equal a template's gets
   * each listed skill the member may select, once per agent, through the same owner-checked action. The page
   * records the agent when it is done, so a skill the member removes later stays removed. A new agent made from a
   * template is matched the same way when the list is read after it is added. A transport failure records nothing,
   * so the next page load tries again. This grants nothing: the content service checks every selection. */
  let templateDone = new Set(page.templateSkills?.done ?? []), templateRun = false, templateStopped = false;
  // How long this page keeps asking for a template skill the catalog does not offer yet.
  const TEMPLATE_WAIT_MS = 10 * 60 * 1000, templateFirst = new Map<string, number>();
  // A first message waits this long for the agent's template skills, so the turn can read them.
  // The content service can take 50 seconds to offer a just-published revision, so the wait outlasts that,
  // and the page asks often while a message can be waiting.
  const TEMPLATE_SEND_WAIT_MS = 60_000, TEMPLATE_RETRY_SOON_MS = 5_000, TEMPLATE_RETRY_MS = 30_000;
  function templateSelecting() {
    const bot = knownBots.find(item => item.id === currentBot);
    // A new agent counts before its first selection starts, because the list read that starts it can come later.
    return !templateStopped && !!page.templateSkills?.url && !!bot && !bot.shared && !bot.kind && !templateDone.has(bot.id)
      && TEMPLATES.some(item => templateInstructions(item) === bot.instructions);
  }
  async function templateSkillsReady() {
    // A message can go out before the list that names a new agent is read.
    if (!knownBots.some(item => item.id === currentBot)) await refreshBots();
    if (!templateSelecting()) return;
    status('Setting up this agent’s skills…');
    const end = Date.now() + TEMPLATE_SEND_WAIT_MS;
    while (!stopped && templateSelecting() && Date.now() < end) await new Promise(done => setTimeout(done, 250));
    status('');
  }
  async function applyTemplateSkills() {
    const url = page.templateSkills?.url;
    if (!url || templateRun || stopped) return;
    const due = knownBots.flatMap(bot => {
      if (bot.shared || bot.kind || templateDone.has(bot.id)) return [];
      const template = TEMPLATES.find(item => templateInstructions(item) === bot.instructions);
      return template ? [{bot, template}] : [];
    });
    if (!due.length) return;
    templateRun = true;
    const done: string[] = [];
    let retryLater = false, retrySoon = false;
    try {
      for (const {bot, template} of due) {
        // A skill the catalog does not offer yet (a just-published revision the content service has not
        // read) stays due for a while, and the agent is not recorded, so a later read of the list selects it.
        // A selected skill and a lasting refusal (the agent is full) count as done; so does a skill still missing
        // after the wait, because a company may never offer it.
        let waiting = false;
        for (const name of templateSkills(template)) {
          const {skill, refused} = await selectCatalogSkill(bot.id, name);
          if (!skill || (refused && !/already selected|at most/.test(refused))) waiting = true;
        }
        const first = templateFirst.get(bot.id) ?? Date.now();
        templateFirst.set(bot.id, first);
        if (waiting && Date.now() - first < TEMPLATE_WAIT_MS) {
          retryLater = true;
          retrySoon ||= Date.now() - first < TEMPLATE_SEND_WAIT_MS;
          if (bot.id === currentBot && !stopped) void refreshSkills(epoch);
          continue;
        }
        done.push(bot.id);
        templateDone.add(bot.id);
        if (bot.id === currentBot && !stopped) void refreshSkills(epoch);
      }
    } catch (_) {
      // Stop at a failed read or selection; what finished is still recorded.
      templateStopped = true;
    } finally {
      templateRun = false;
      if (retryLater && !stopped) setTimeout(() => void applyTemplateSkills(), retrySoon ? TEMPLATE_RETRY_SOON_MS : TEMPLATE_RETRY_MS);
    }
    if (!done.length) return;
    done.forEach(id => templateDone.add(id));
    try {
      const response = await fetch(url, {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': page.csrf}, body: JSON.stringify({done})});
      const value = response.ok && !response.redirected ? await response.json() : null;
      if (Array.isArray(value?.done)) templateDone = new Set(value.done);
    } catch (_) {
      // Not recorded: the next page load selects again, and a selected skill stays selected.
    }
  }
  setCommandHandler('skills', async argument => {
    if (stopped || !page.openSkills) throw new CommandRefused('Skills are not available here.');
    const [word = '', ...rest] = argument.trim().split(/\s+/);
    const text = rest.join(' ');
    if (!word) {
      page.openSkills();
      return 'Skills are open.';
    }
    if (word === 'search') {
      const found = await catalogSkills(text);
      if (!found.length) return text ? `No Platform or Company skill matches ${text}.` : 'Skills Hub has no Platform or Company skills.';
      return `${found.length === 20 ? 'First 20 matches' : found.length + (found.length === 1 ? ' match' : ' matches')}: `
        + found.map(skill => `${skill.name} (${skill.scope})`).join(', ') + '. Add one with /skills add and its name.';
    }
    if (word !== 'add' && word !== 'remove') throw new CommandRefused('Use /skills, /skills search text, /skills add name, or /skills remove name.');
    if (!text) throw new CommandRefused(`Name the skill: /skills ${word} name.`);
    const bot = currentBot, attempt = epoch;
    if (!bot || !knownBots.some(item => item.id === bot && !item.shared))
      throw new CommandRefused('You can change the skills of your own agents only.');
    if (word === 'remove') {
      await request('bot_skill_catalog_remove', {bot, name: text});
      if (!stopped && attempt === epoch) void refreshSkills(attempt);
      return done(`Removed ${text} from this agent.`);
    }
    const {skill, refused} = await selectCatalogSkill(bot, text);
    if (!skill) throw new CommandRefused(`No Platform or Company skill is called ${text}. Find one with /skills search.`);
    if (refused) throw new CommandRefused(refused);
    if (!stopped && attempt === epoch) void refreshSkills(attempt);
    return done(`Added ${skill.name} to this agent.`);
  });
  setCommandHandler('agent', async name => {
    const wanted = name.toLocaleLowerCase();
    const found = knownBots.filter(bot => (bot.name || '').trim().toLocaleLowerCase() === wanted);
    if (stopped || found.length === 0) throw new CommandRefused(`You have no agent called ${name}. Type /agent and the name of one of your agents.`);
    if (found.length > 1) throw new CommandRefused(`More than one of your agents is called ${name}. Choose it in the list of agents.`);
    const bot = found[0];
    if (bot.suspended) throw new CommandRefused(`${bot.name} is suspended.`);
    // The rail's own button, so an open room or drawer closes as it does for a click.
    const button = document.querySelector<HTMLButtonElement>(`#bot-list .bot-item[data-bot="${bot.id}"]`);
    if (button && !button.disabled) button.click(); else await selectBot(bot.id);
    return `Switched to ${bot.name}.`;
  });
  setCommandHandler('link', async () => {
    if (!usable()) throw new CommandRefused('Open a conversation first.');
    // The same address the page keeps in its conversation link (app.tsx conversationLink).
    const link = location.origin + '/#conversation=' + conversation;
    try { await navigator.clipboard.writeText(link); }
    catch { throw new CommandRefused('The link could not be copied. Your browser did not allow it.'); }
    return done('The link to this conversation is copied.');
  });
  // ADR 0202 amendment of 2026-10-21: the header's Rename control and /rename call this one action.
  setRenamer(async title => {
    const owner = conversation;
    if (!usable() || !owner) throw new TitleRefused('Open a conversation first.');
    let result: {title?: unknown; renamed?: unknown};
    try { result = await request('rename', {conversation: owner, title}); }
    catch (exc) {
      if ((exc as ClientError).status === 404) throw new TitleRefused('This conversation could not be renamed. Reload the page and try again.');
      throw exc;
    }
    if (!result || typeof result.title !== 'string') throw new Error('The title could not be confirmed.');
    const saved = {conversation: owner, title: result.title, renamed: result.renamed === true};
    if (recent) recent = recent.map(item => item.conversation === owner ? {...item, title: saved.title, renamed: saved.renamed} : item);
    if (owner === conversation) setConversationTitle(saved);
    renderRail();
    return saved;
  });
  // An agent's past conversations, and reopening one as its current conversation.
  setPastLister(async (bot, before) => {
    const page = await request<{conversations?: PastConversation[]; next_before?: unknown} | null>('past_conversations', before === null ? {bot} : {bot, before});
    return {conversations: Array.isArray(page?.conversations) ? page.conversations.filter(item => uuid(item?.conversation)) : [],
      next_before: typeof page?.next_before === 'number' ? page.next_before : null};
  });
  setReopener(async (bot, target) => {
    if (stopped) return;
    await request('reopen_conversation', {conversation: target});
    if (bot === currentBot) { await openWithRetry(target, () => !stopped); renderRail(); }
    else await selectBot(bot);
  });
  setPastRenamer(async (target, title) => {
    let result: {title?: unknown; renamed?: unknown};
    try { result = await request('rename', {conversation: target, title}); }
    catch (exc) {
      if ((exc as ClientError).status === 404) throw new TitleRefused('This conversation could not be renamed. Reload the page and try again.');
      throw exc;
    }
    if (!result || typeof result.title !== 'string') throw new Error('The title could not be confirmed.');
    return {title: result.title, renamed: result.renamed === true};
  });
  // /resume opens the list that the agent's ⋯ menu opens.
  setCommandHandler('resume', () => {
    const bot = knownBots.find(item => item.id === currentBot);
    if (stopped || !bot || roomOpen()) throw new CommandRefused('Open a conversation with your agent first.');
    if (bot.kind || bot.suspended) throw new CommandRefused(`${bot.name} has no past conversations to reopen.`);
    window.dispatchEvent(new CustomEvent(PAST_EVENT, {detail: {bot: bot.id, name: bot.name}}));
    return done('');
  });
  // ADR 0204: the rail's search box and /search call this one action.
  setSearcher(async (query, cursor) => {
    if (stopped) throw new SearchRefused('Search is not available here.');
    let found: {results?: unknown; cursor?: unknown};
    try { found = await request('conversation_search', cursor ? {query, cursor} : {query}); }
    catch (exc) {
      if ((exc as ClientError).status === 404) throw new SearchRefused(cursor
        ? 'Your conversations changed since this search. Search again.' : 'The search did not work. Reload the page and try again.');
      throw exc;
    }
    const results = Array.isArray(found?.results) ? (found.results as SearchResult[]).filter(item => uuid(item?.conversation)) : [];
    return {results, cursor: typeof found?.cursor === 'string' ? found.cursor : null};
  });
  // ADR 0204: a result opens its conversation as the bot list does, then shows the matching turn.
  setResultOpener(async result => {
    if (stopped) return;
    if (result.conversation !== conversation || roomOpen()) {
      const button = result.bot ? document.querySelector<HTMLButtonElement>(`#bot-list .bot-item[data-bot="${result.bot}"]`) : null;
      if (button && !button.disabled) button.click();
      else if (result.bot && knownBots.some(item => item.id === result.bot)) await selectBot(result.bot);
      else await openWithRetry(result.conversation, () => !stopped);
      for (let tries = 0; tries < 100 && !stopped && (conversation !== result.conversation || !pages); tries++) await sleep(100);
      if (conversation !== result.conversation) throw new SearchRefused('This conversation is no longer available. Search again.');
    }
    if (document.getElementById('navigation-rail')?.closest('dialog[open]')) document.getElementById('close-navigation')?.click();
    if (!result.message) { composer.focus(); return; }
    const owner = conversation;
    for (let tries = 0; tries < 80 && !stopped && owner === conversation; tries++) {
      const turn = history.querySelector<HTMLElement>(`article.chat-turn[data-message="${result.message}"]`);
      if (turn) {
        turn.tabIndex = -1;
        turn.classList.add('search-hit');
        turn.scrollIntoView({block: 'center'});
        turn.focus({preventScroll: true});
        setTimeout(() => turn.classList.remove('search-hit'), 6000);
        return;
      }
      const active = pages, oldest = active?.turns[0]?.cursor;
      if (active && active.before !== null && typeof result.turn === 'number' && typeof oldest === 'number' && result.turn < oldest) {
        await active.older();
        if (!stopped && owner === conversation && active === pages) render(active.turns);
      } else await sleep(100);
    }
    if (owner === conversation) throw new SearchRefused('The conversation is open, but the matching message could not be shown.');
  });
  setCommandHandler('rename', async title => {
    if (!usable()) throw new CommandRefused('Open a conversation first.');
    try {
      const result = await renameConversation(title);
      return done(`Conversation renamed to ${result.title}.`);
    } catch (exc) {
      throw new CommandRefused(exc instanceof TitleRefused ? exc.message : 'The title could not be saved. Try again in a moment.');
    }
  });
  const notesOff = () => new CommandRefused(NOTES_OFF, {label: 'Start computer', run: async () => {
    try { await startComputer(); }
    catch (exc) { throw new CommandRefused((await notesStartFailure(exc)).message); }
    return 'Starting your computer. Send the note again when it is on.';
  }});
  // ADR 0202 amendment of 2026-10-22: /remember adds one dated line to the notes
  // through the Files edge, with no model turn; /memory opens the notes beside the chat.
  // The /memory command and the Open notes control of a saved note's row.
  const openNotes = async () => {
    const bot = currentBot;
    if (stopped || !bot || roomOpen()) throw new CommandRefused('Open a conversation with your agent first.');
    if (!await computerStart.awake()) throw notesOff();
    openBeside({kind: 'notes', bot});
    return 'The notes of this agent are open.';
  };
  setCommandHandler('remember', async text => {
    const bot = currentBot, owner = conversation;
    if (stopped || !bot || !owner || roomOpen()) throw new CommandRefused('Open a conversation with your agent first.');
    const shared = /^shared(?:\s|$)/.test(text), note = shared ? text.slice(6).trim() : text;
    if (!note) throw new CommandRefused('Type /remember shared and what all your agents should remember.');
    // Owner request 2026-10-23: a computer that is starting, or off, is started and awaited first.
    if (!await computerStart.awake()) throw notesOff();
    try { await appendNote(shared ? 'shared' : 'bot', bot, note); }
    catch (error) {
      if (error instanceof NotesError && error.reason === 'off') throw notesOff();
      throw new CommandRefused(error instanceof NotesError ? error.message : 'The note was not confirmed. Type /memory to check the notes before you try again.');
    }
    // Owner request 2026-10-23: the saved note also shows in the conversation, where it was typed.
    // The row is this tab's own; it is not a message and the bot does not read it.
    const turns = owner === conversation ? lastTurns : [];
    addLocalNotice({conversation: owner, after: turns.length ? turns[turns.length - 1].message : null, tone: 'success',
      title: shared ? 'Saved to the shared notes' : "Saved to this agent's notes", quote: note,
      action: {label: 'Open notes', run: openNotes}});
    return done(shared ? 'Saved to the shared notes of your agents.' : "Saved to this agent's notes.");
  });
  setCommandHandler('memory', openNotes);
  // ADR 0202 /learn: one ordinary turn of the member's with host-composed text. The bot
  // can only draft; the card under its reply is where the member saves or cancels.
  setCommandHandler('learn', async topic => {
    if (!usable()) throw new CommandRefused('Open a conversation with your agent first.');
    if (topic.length > 200) throw new CommandRefused('Keep the /learn topic to 200 characters or fewer.');
    if (/[\u0000-\u001f\u007f]/.test(topic)) throw new CommandRefused('Write the /learn topic on one line.');
    const owner = conversation!;
    try { await request('learn', {conversation: owner, request: crypto.randomUUID(), topic}); }
    catch { throw new CommandRefused('The agent could not be asked for a draft. Try again in a moment.'); }
    return done('Asked the agent to draft a skill. The draft shows under its reply, and nothing is saved until you choose Save.');
  });
  setCommandHandler('routine', () => {
    if (!routinesView || !usable()) throw new CommandRefused('Routines are not available here.');
    // The "Add a routine" control: it starts the request in the composer.
    composer.setDraft('Every weekday at 9:00, wake up and '); composer.focus();
    return 'Finish the routine request and send it.';
  });
  window.addEventListener('pagehide', () => { stopped = true; ++epoch; stream?.abort(); clearInterval(recoveryTimer); });
  start();
  return {
    /** Put text in the composer and focus it, as a starter question does. */
    draft(text: string) { composer.setDraft(text); composer.focus(); },
  };
}
