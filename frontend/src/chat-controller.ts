/* The chat page's conversation controller (ADR 0084 standalone entry).
 *
 * A faithful port of tenancy/static/tenancy/chat.js: the dated comments in ./chat/*
 * are that file's incident history and each rule is kept as it was. The page elements
 * are injected, so the standalone application and the test harness drive the same
 * controller; the template page was removed in ADR 0084 step 4b. It holds no authority:
 * the chat edge authorizes every call. */
import {mountComposer} from './composer';
import {typingStart} from './typing-start';
import {createBotsController} from './chat/bots';
import {createChatCache} from './chat/cache';
import {registerChatCommands} from './chat/commands';
import {createLifecycleController} from './chat/lifecycle';
import {mountChatPanels} from './chat/panels';
import {createRecapController} from './chat/recap';
import {createSkillsController} from './chat/skills-controller';
import {startChatSession} from './chat/startup';
import {createStreamController} from './chat/stream';
import {createSubmissionController} from './chat/submission';
import {createChatTransport} from './chat/transport';
import {
  createChatState,
  createChatStorage,
  extensionAssistantOpen,
  roomOpen,
  type ChatContext,
  type ChatOps,
  type ChatPage,
  type ChatTransport,
  type ChatViews,
} from './chat/types';
import {installWindowHooks} from './chat/window-hooks';

export type {ChatPage};

export function startChat(page: ChatPage) {
  const state = createChatState();
  const storage = createChatStorage(state);
  const cache = createChatCache();
  const status = (text: string) => page.status(text);
  const failure = (message: string) => page.failure(message);

  const transport = {} as ChatTransport;
  const views = {} as ChatViews;
  const ops = {} as ChatOps;

  const composer = mountComposer(page.composer, {
    submit: (text, files, spoken) => ops.submitText(text, files, spoken),
    create: () => ops.newConversation(),
    error: failure,
    warmup: () => transport.warmup(),
    stop: () => ops.stopRunning(),
    typed: (text, spoken) => {
      if (state.conversation) storage.keepDraft(state.conversation, {text, spoken});
    },
  });

  // Owner request 2026-10-23: the first keystroke starts the member's own computer through the
  // Files start route when it is off. That start has no unused-session limit, so the ADR 0183
  // hint is sent only when Files cannot tell the computer's state.
  const computerStart = typingStart(note => composer.showStart(note));

  function drawHeader() {
    if (roomOpen() || extensionAssistantOpen()) return;
    page.botLine(state.header.name);
    window.dispatchEvent(new CustomEvent('platform-desktop-caption', {detail: state.header.caption}));
    page.caption(state.header.caption);
  }

  const ctx: ChatContext = {
    page,
    state,
    storage,
    cache,
    composer,
    computerStart,
    status,
    failure,
    drawHeader,
    transport,
    views,
    ops,
  };

  Object.assign(transport, createChatTransport(ctx));
  const panels = mountChatPanels(ctx);
  const skills = createSkillsController(ctx);
  const bots = createBotsController(ctx);
  const submission = createSubmissionController(ctx);
  const stream = createStreamController(ctx);
  const lifecycle = createLifecycleController(ctx);
  const recap = createRecapController(ctx);

  const wiredViews: ChatViews = {
    view: panels.view,
    routinesView: panels.routinesView,
    jobsView: panels.jobsView,
    skillsView: skills.skillsView,
    botsView: bots.botsView,
  };
  Object.assign(views, wiredViews);

  const wiredOps: ChatOps = {
    signedOut: lifecycle.signedOut,
    acceptPage: panels.acceptPage,
    readHistory: panels.readHistory,
    render: submission.render,
    stopRunning: submission.stopRunning,
    submitText: submission.submitText,
    open: lifecycle.open,
    openWithRetry: bots.openWithRetry,
    openLive: lifecycle.openLive,
    newConversation: lifecycle.newConversation,
    resetBotContext: lifecycle.resetBotContext,
    selectBot: bots.selectBot,
    prefetchBot: bots.prefetchBot,
    fetchConversationBot: bots.fetchConversationBot,
    showBot: bots.showBot,
    refreshBots: bots.refreshBots,
    renderRail: bots.renderRail,
    refreshConversations: bots.refreshConversations,
    refreshBotConversations: bots.refreshBotConversations,
    showTitle: bots.showTitle,
    reconcileActive: bots.reconcileActive,
    newestLive: bots.newestLive,
    rememberedBot: bots.rememberedBot,
    firstLoginBot: bots.firstLoginBot,
    openingContext: bots.openingContext,
    refreshSchedules: panels.refreshSchedules,
    refreshJobs: panels.refreshJobs,
    followJobs: panels.followJobs,
    seedSkillsFromCache: skills.seedSkillsFromCache,
    refreshSkills: skills.refreshSkills,
    refreshSelectedSkills: skills.refreshSelectedSkills,
    catalogSkills: skills.catalogSkills,
    selectCatalogSkill: skills.selectCatalogSkill,
    templateSkillsReady: skills.templateSkillsReady,
    applyTemplateSkills: skills.applyTemplateSkills,
    resubscribe: stream.resubscribe,
    watch: stream.watch,
    reconcileVisibleTurn: stream.reconcileVisibleTurn,
    arrive: recap.arrive,
    comeBack: recap.comeBack,
    showRecap: recap.show,
  };
  Object.assign(ops, wiredOps);

  installWindowHooks(ctx);
  registerChatCommands(ctx);
  lifecycle.bindEvents();
  recap.bindEvents();
  void startChatSession(ctx);

  return {
    /** Put text in the composer and focus it, as a starter question does. */
    draft(text: string) { composer.setDraft(text); composer.focus(); },
  };
}
