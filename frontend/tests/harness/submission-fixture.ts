import {chatMachineReducer, createChatMachineState, type ChatMachineEvent} from '../../src/chat/machine';
import {createSubmissionController} from '../../src/chat/submission';
import type {ChatContext} from '../../src/chat/types';
import {clearToasts, getToasts} from '../../src/toast';

export {clearToasts, getToasts};

export function makeHarness(initialConversation: string) {
  let machine = createChatMachineState();
  machine = chatMachineReducer(machine, {type: 'BOT_AVAILABLE', botId: 'bot-a', computerOnDemand: false});
  machine = chatMachineReducer(machine, {type: 'CONVERSATION_OPEN_START'});

  const submitted: unknown[] = [];
  const requested: Array<{action: string; payload: unknown}> = [];
  const statuses: string[] = [];
  const drafts = new Map<string, {text: string; spoken?: boolean; request?: string}>();
  let resolveSkills!: () => void;
  const skillsReady = new Promise<void>(resolve => { resolveSkills = resolve; });

  const state = {
    get machine() { return machine; },
    dispatch(event: ChatMachineEvent) { machine = chatMachineReducer(machine, event); },
    conversation: initialConversation as string | null,
    token: 'tok-1',
    pending: null,
    pendingFiles: [] as File[],
    retried: undefined as string[] | undefined,
    lastSentAt: 0,
    lastTurns: [],
    railRunning: false,
    knownBots: [],
    header: {name: 'Agent A', caption: ''},
  };

  const switchConversation = (nextConversation: string, nextBot: string) => {
    state.conversation = nextConversation;
    state.dispatch({type: 'BOT_AVAILABLE', botId: nextBot, computerOnDemand: false});
    state.dispatch({type: 'CONVERSATION_OPEN_START'});
  };

  const ctx = {
    page: {
      history: {dataset: {} as Record<string, string>},
      clearFailure() {},
      status() {},
      failure() {},
    },
    views: {
      view: {
        update() {},
      },
    },
    state,
    storage: {
      draft: (conversation: string) => drafts.get(conversation) ?? null,
      keepDraft: (conversation: string, value: {text: string; spoken?: boolean; request?: string}) => {
        drafts.set(conversation, value);
      },
      clearSentDraft() {},
      remember() {},
    },
    composer: {
      setAvailability() {},
    },
    status(text: string) {
      statuses.push(text);
    },
    failure() {},
    transport: {
      async authorize() {},
      async request(action: string, payload: unknown) {
        requested.push({action, payload});
        return {steered: false};
      },
      async submit(submission: unknown) {
        submitted.push(submission);
        return true;
      },
    },
    ops: {
      templateSkillsReady: () => skillsReady,
      readHistory: async () => [],
      refreshConversations: async () => {},
      renderRail() {},
      showBot: async () => {},
      signedOut() {},
    },
  } as unknown as ChatContext;

  const controller = createSubmissionController(ctx);
  return {controller, state, submitted, requested, statuses, resolveSkills, switchConversation};
}
