/* Pure chat lifecycle state machine (leaf module: zero imports from ./chat/*).
 * Models startup, bot availability, epoch-guarded SSE streaming, and turn submission
 * as discriminated unions so impossible flag combinations cannot be represented. */

export type StartupPhase =
  | 'idle'
  | 'authorizing'
  | 'loading'
  | 'retrying'
  | 'ready'
  | 'unavailable'
  | 'superseded';

export type BotAvailability =
  | {status: 'loading'; hintBotId: string | null}
  | {status: 'available'; botId: string | null; computerOnDemand: boolean}
  | {status: 'missing'};

export type StreamPhase =
  | 'idle'
  | 'connecting'
  | 'streaming'
  | 'resubscribing'
  | 'reconciling'
  | 'backoff'
  | 'stopped';

export type StreamState = {
  phase: StreamPhase;
  epoch: number;
  failures: number;
  reconciling: boolean;
  resubscribing: boolean;
};

export type SubmissionPhase = 'idle' | 'uploading' | 'admitting';

export type SubmissionState = {
  phase: SubmissionPhase;
  stoppingRuns: ReadonlySet<string>;
  activeRequest: string | null;
  admittingRequests: ReadonlySet<string>;
};

export type ChatMachineState = {
  stopped: boolean;
  epoch: number;
  startup: StartupPhase;
  bot: BotAvailability;
  stream: StreamState;
  submission: SubmissionState;
  choice: number;
  followed: number;
  selectingBot: string | null;
};

export type ChatMachineEvent =
  | {type: 'STARTUP_AUTHORIZING'}
  | {type: 'STARTUP_LOADING'}
  | {type: 'STARTUP_RETRYING'}
  | {type: 'STARTUP_READY'}
  | {type: 'STARTUP_UNAVAILABLE'}
  | {type: 'STARTUP_SUPERSEDE'}
  | {type: 'CONVERSATION_OPEN_START'}
  | {type: 'CONVERSATION_OPEN_FAILED'}
  | {type: 'BOT_LOADING'; hintBotId?: string | null}
  | {type: 'BOT_AVAILABLE'; botId: string | null; computerOnDemand: boolean}
  | {type: 'BOT_MISSING'}
  | {type: 'BOT_CHOICE_START'; botId: string}
  | {type: 'BOT_SELECT_START'; botId: string}
  | {type: 'BOT_SELECT_END'; botId: string}
  | {type: 'LINK_FOLLOWED'}
  | {type: 'STREAM_CONNECTING'; epoch: number}
  | {type: 'STREAM_STREAMING'; epoch: number}
  | {type: 'STREAM_RESUBSCRIBE'; epoch?: number}
  | {type: 'STREAM_RESUBSCRIBE_CONSUMED'; epoch: number}
  | {type: 'STREAM_RECONCILE_START'; epoch: number; stalled: boolean}
  | {type: 'STREAM_RECONCILE_END'; epoch: number}
  | {type: 'STREAM_BACKOFF'; epoch: number; failures: number}
  | {type: 'STREAM_STOPPED'; epoch?: number}
  | {type: 'SUBMISSION_UPLOAD_START'}
  | {type: 'SUBMISSION_UPLOAD_END'}
  | {type: 'ADMISSION_START'; request: string}
  | {type: 'ADMISSION_LEFT'}
  | {type: 'ADMISSION_FINISH'; request: string}
  | {type: 'STOP_RUN_START'; run: string}
  | {type: 'STOP_RUN_END'; run: string}
  | {type: 'SHUTDOWN'};

export function createChatMachineState(): ChatMachineState {
  return {
    stopped: false,
    epoch: 0,
    startup: 'idle',
    bot: {status: 'loading', hintBotId: null},
    stream: {phase: 'idle', epoch: 0, failures: 0, reconciling: false, resubscribing: false},
    submission: {phase: 'idle', stoppingRuns: new Set(), activeRequest: null, admittingRequests: new Set()},
    choice: 0,
    followed: 0,
    selectingBot: null,
  };
}

function advanceStartup(current: StartupPhase, target: StartupPhase): StartupPhase {
  if (current === 'superseded' || current === 'unavailable' || current === 'ready') return current;
  return target;
}

function supersedeStartup(current: StartupPhase): StartupPhase {
  return current === 'ready' || current === 'unavailable' ? current : 'superseded';
}

export function chatMachineReducer(state: ChatMachineState, event: ChatMachineEvent): ChatMachineState {
  if (state.stopped && event.type !== 'SHUTDOWN') return state;

  switch (event.type) {
    case 'STARTUP_AUTHORIZING': {
      const startup = advanceStartup(state.startup, 'authorizing');
      return startup === state.startup ? state : {...state, startup};
    }
    case 'STARTUP_LOADING': {
      const startup = advanceStartup(state.startup, 'loading');
      return startup === state.startup ? state : {...state, startup};
    }
    case 'STARTUP_RETRYING': {
      const startup = advanceStartup(state.startup, 'retrying');
      return startup === state.startup ? state : {...state, startup};
    }
    case 'STARTUP_READY': {
      const startup = advanceStartup(state.startup, 'ready');
      return startup === state.startup ? state : {...state, startup};
    }
    case 'STARTUP_UNAVAILABLE': {
      const startup = state.startup === 'superseded' || state.startup === 'ready' ? state.startup : 'unavailable';
      return startup === state.startup ? state : {...state, startup};
    }
    case 'STARTUP_SUPERSEDE': {
      const startup = supersedeStartup(state.startup);
      return startup === state.startup ? state : {...state, startup};
    }
    case 'CONVERSATION_OPEN_START': {
      const epoch = state.epoch + 1;
      return {
        ...state,
        epoch,
        // Preserve in-flight reconciling guard across conversation switches until its finally runs.
        stream: {phase: 'idle', epoch, failures: 0, reconciling: state.stream.reconciling, resubscribing: false},
        // Foreground admission wait ends on conversation switch; admittingRequests keeps
        // in-flight request IDs so returning shows them as still sending.
        submission: {
          ...state.submission,
          phase: 'idle',
          activeRequest: null,
        },
      };
    }
    case 'CONVERSATION_OPEN_FAILED':
      return {
        ...state,
        bot: {status: 'loading', hintBotId: null},
      };
    case 'BOT_LOADING':
      return {
        ...state,
        bot: {status: 'loading', hintBotId: event.hintBotId ?? null},
      };
    case 'BOT_AVAILABLE':
      return {
        ...state,
        bot: {status: 'available', botId: event.botId, computerOnDemand: event.computerOnDemand},
      };
    case 'BOT_MISSING':
      return {
        ...state,
        bot: {status: 'missing'},
      };
    case 'BOT_CHOICE_START':
      return {
        ...state,
        startup: supersedeStartup(state.startup),
        choice: state.choice + 1,
      };
    case 'BOT_SELECT_START':
      return state.selectingBot === event.botId ? state : {...state, selectingBot: event.botId};
    case 'BOT_SELECT_END':
      return state.selectingBot === event.botId ? {...state, selectingBot: null} : state;
    case 'LINK_FOLLOWED':
      return {
        ...state,
        startup: supersedeStartup(state.startup),
        followed: state.followed + 1,
      };
    case 'STREAM_CONNECTING':
      if (event.epoch !== state.epoch) return state;
      return {
        ...state,
        stream: {
          ...state.stream,
          phase: 'connecting',
          epoch: event.epoch,
        },
      };
    case 'STREAM_STREAMING':
      if (event.epoch !== state.epoch) return state;
      return {
        ...state,
        stream: {
          ...state.stream,
          phase: 'streaming',
          epoch: event.epoch,
          failures: 0,
        },
      };
    case 'STREAM_RESUBSCRIBE': {
      const targetEpoch = event.epoch ?? state.epoch;
      if (targetEpoch !== state.epoch || state.stream.phase === 'stopped') return state;
      return {
        ...state,
        stream: {
          ...state.stream,
          phase: 'resubscribing',
          epoch: state.epoch,
          resubscribing: true,
        },
      };
    }
    case 'STREAM_RESUBSCRIBE_CONSUMED':
      if (event.epoch !== state.epoch || !state.stream.resubscribing) return state;
      return {
        ...state,
        stream: {
          ...state.stream,
          resubscribing: false,
          phase: state.stream.phase === 'resubscribing' ? 'connecting' : state.stream.phase,
        },
      };
    case 'STREAM_RECONCILE_START': {
      if (event.epoch !== state.epoch) return state;
      const canResubscribe = event.stalled && state.stream.phase !== 'stopped';
      return {
        ...state,
        stream: {
          ...state.stream,
          reconciling: true,
          resubscribing: state.stream.resubscribing || canResubscribe,
          phase: canResubscribe ? 'resubscribing' : state.stream.phase,
        },
      };
    }
    case 'STREAM_RECONCILE_END':
      if (!state.stream.reconciling) return state;
      return {
        ...state,
        stream: {
          ...state.stream,
          reconciling: false,
        },
      };
    case 'STREAM_BACKOFF':
      if (event.epoch !== state.epoch || state.stream.phase === 'stopped') return state;
      return {
        ...state,
        stream: {
          ...state.stream,
          phase: 'backoff',
          failures: Math.max(0, Math.min(event.failures, 16)),
        },
      };
    case 'STREAM_STOPPED': {
      const targetEpoch = event.epoch ?? state.epoch;
      if (targetEpoch !== state.epoch) return state;
      return {
        ...state,
        stream: {
          ...state.stream,
          phase: 'stopped',
          reconciling: false,
          resubscribing: false,
        },
      };
    }
    case 'SUBMISSION_UPLOAD_START':
      return {
        ...state,
        submission: {...state.submission, phase: 'uploading'},
      };
    case 'SUBMISSION_UPLOAD_END':
      if (state.submission.phase !== 'uploading') return state;
      return {
        ...state,
        submission: {...state.submission, phase: 'idle'},
      };
    case 'ADMISSION_START': {
      const next = new Set(state.submission.admittingRequests);
      next.add(event.request);
      return {
        ...state,
        submission: {
          ...state.submission,
          phase: 'admitting',
          activeRequest: event.request,
          admittingRequests: next,
        },
      };
    }
    case 'ADMISSION_LEFT':
      return {
        ...state,
        submission: {
          ...state.submission,
          phase: state.submission.phase === 'admitting' ? 'idle' : state.submission.phase,
          activeRequest: null,
        },
      };
    case 'ADMISSION_FINISH': {
      if (!state.submission.admittingRequests.has(event.request)
          && state.submission.activeRequest !== event.request) {
        return state;
      }
      const next = new Set(state.submission.admittingRequests);
      next.delete(event.request);
      const clearActive = state.submission.activeRequest === event.request;
      return {
        ...state,
        submission: {
          ...state.submission,
          phase: clearActive && state.submission.phase === 'admitting' ? 'idle' : state.submission.phase,
          activeRequest: clearActive ? null : state.submission.activeRequest,
          admittingRequests: next,
        },
      };
    }
    case 'STOP_RUN_START': {
      if (state.submission.stoppingRuns.has(event.run)) return state;
      const next = new Set(state.submission.stoppingRuns);
      next.add(event.run);
      return {
        ...state,
        submission: {...state.submission, stoppingRuns: next},
      };
    }
    case 'STOP_RUN_END': {
      if (!state.submission.stoppingRuns.has(event.run)) return state;
      const next = new Set(state.submission.stoppingRuns);
      next.delete(event.run);
      return {
        ...state,
        submission: {...state.submission, stoppingRuns: next},
      };
    }
    case 'SHUTDOWN': {
      if (state.stopped) return state;
      const epoch = state.epoch + 1;
      return {
        ...state,
        stopped: true,
        epoch,
        startup: state.startup === 'ready' ? 'ready' : 'unavailable',
        stream: {phase: 'stopped', epoch, failures: 0, reconciling: false, resubscribing: false},
        submission: {phase: 'idle', stoppingRuns: new Set(), activeRequest: null, admittingRequests: new Set()},
        selectingBot: null,
      };
    }
  }
}

/* Pure guards and selectors derived from ChatMachineState. */

export const isEpochActive = (state: ChatMachineState, epoch: number): boolean =>
  !state.stopped && state.epoch === epoch;

export const isConversationEpochActive = (
  state: ChatMachineState,
  epoch: number,
  activeConversation: string | null,
  expectedConversation: string | null,
): boolean => !state.stopped && state.epoch === epoch && activeConversation === expectedConversation;

export const isChoiceActive = (state: ChatMachineState, choice: number): boolean =>
  !state.stopped && state.choice === choice;

export const isFollowedActive = (state: ChatMachineState, followed: number): boolean =>
  !state.stopped && state.followed === followed;

export const isBotAvailable = (state: ChatMachineState): boolean =>
  state.bot.status === 'available';

export const isBotMissing = (state: ChatMachineState): boolean =>
  state.bot.status === 'missing';

export const currentBotId = (state: ChatMachineState): string | null =>
  state.bot.status === 'available'
    ? state.bot.botId
    : state.bot.status === 'loading'
      ? state.bot.hintBotId
      : null;

export const isComputerOnDemand = (state: ChatMachineState): boolean =>
  state.bot.status === 'available' && state.bot.computerOnDemand;

export const isStartupSuperseded = (state: ChatMachineState): boolean =>
  state.startup === 'superseded';

export const isStreamResubscribing = (state: ChatMachineState): boolean =>
  state.stream.resubscribing;

export const isStreamReconciling = (state: ChatMachineState): boolean =>
  state.stream.reconciling;

export const isAdmittingRequest = (state: ChatMachineState, request: unknown): boolean =>
  typeof request === 'string' && state.submission.admittingRequests.has(request);

export const isStoppingRun = (state: ChatMachineState, run: unknown): boolean =>
  typeof run === 'string' && state.submission.stoppingRuns.has(run);
