/* Pure desktop session state machine, transition table, reducer, and control derivation.
 * Imports only ./types so the module graph stays a strict DAG. */
import type {DesktopControlsState, DesktopPhase} from './types';

export type DesktopSession =
  | {phase: 'unavailable'}
  | {phase: 'off'}
  | {phase: 'ended'; reason: string}
  | {phase: 'busy'}
  | {phase: 'failed'}
  | {phase: 'starting'; epoch: number; boundCsrf: string | null; ticketIssued: boolean}
  | {phase: 'connecting'; epoch: number; mode: 'interactive' | 'watching'; boundCsrf: string; ticketIssued: boolean; sharedRun?: string | null}
  | {phase: 'ready'; epoch: number; boundCsrf: string; sharedRun: string | null}
  | {phase: 'watching'; epoch: number; boundCsrf: string}
  | {phase: 'releasing'; epoch: number; wasWatching: boolean; unconfirmed?: boolean};

export type WatchTracker = {
  watchCsrf: string | null;
  autoWatch: boolean;
  watchedGeneration: unknown;
  browserUsed: boolean;
  activeRun: string | null;
  watchedMode: 'interactive' | 'automated' | null;
  watchState: string;
  runAgentName: string | null;
  runAgentCurrent: boolean;
  runAgentFor: string | null;
  botAvailable: boolean;
};

export type TakeControlState =
  | {kind: 'idle'}
  | {kind: 'armed'; run: string; until: number}
  | {kind: 'taking'; run: string};

export type DesktopMachineState = {
  available: boolean;
  epoch: number;
  session: DesktopSession;
  watch: WatchTracker;
  takeControl: TakeControlState;
  status: string;
  note: string;
  error: string;
  displayFailed: boolean;
  caption: string;
  shortcuts: boolean;
};

export const DESKTOP_TRANSITIONS: Record<DesktopPhase, readonly DesktopPhase[]> = {
  unavailable: ['unavailable', 'off', 'starting', 'connecting', 'releasing', 'busy', 'failed'],
  off: ['off', 'starting', 'connecting', 'releasing', 'busy', 'failed', 'unavailable'],
  ended: ['ended', 'starting', 'connecting', 'releasing', 'busy', 'failed', 'unavailable', 'off'],
  busy: ['busy', 'starting', 'connecting', 'releasing', 'failed', 'unavailable', 'off'],
  failed: ['failed', 'starting', 'connecting', 'releasing', 'busy', 'unavailable', 'off'],
  starting: ['starting', 'connecting', 'releasing', 'busy', 'failed', 'unavailable'],
  connecting: ['connecting', 'ready', 'watching', 'releasing', 'failed', 'unavailable'],
  ready: ['ready', 'releasing', 'failed', 'unavailable'],
  watching: ['watching', 'releasing', 'failed', 'unavailable'],
  releasing: ['releasing', 'off', 'ended', 'failed', 'unavailable'],
};

export function canTransition(from: DesktopPhase, to: DesktopPhase): boolean {
  return DESKTOP_TRANSITIONS[from].includes(to);
}

export function createInitialDesktopMachine(init: {
  available: boolean;
  caption: string;
  status: string;
  note: string;
}): DesktopMachineState {
  return {
    available: init.available,
    epoch: 0,
    session: init.available ? {phase: 'off'} : {phase: 'unavailable'},
    watch: {
      watchCsrf: null,
      autoWatch: true,
      watchedGeneration: null,
      browserUsed: false,
      activeRun: null,
      watchedMode: null,
      watchState: '',
      runAgentName: null,
      runAgentCurrent: true,
      runAgentFor: null,
      botAvailable: false,
    },
    takeControl: {kind: 'idle'},
    status: init.status,
    note: init.note,
    error: '',
    displayFailed: false,
    caption: init.caption,
    shortcuts: false,
  };
}

// Pure selectors
export const currentEpoch = (s: DesktopMachineState): number => s.epoch;
export const isWatching = (s: DesktopMachineState): boolean =>
  s.session.phase === 'watching' || (s.session.phase === 'connecting' && s.session.mode === 'watching');
export const isClosing = (s: DesktopMachineState): boolean =>
  s.session.phase === 'releasing' && !s.session.unconfirmed;
export const isOpening = (s: DesktopMachineState): boolean =>
  s.session.phase === 'starting' || (s.session.phase === 'connecting' && s.session.mode === 'interactive');
export const isTicketIssued = (s: DesktopMachineState): boolean =>
  (s.session.phase === 'starting' || s.session.phase === 'connecting') && s.session.ticketIssued;
export const currentBoundCsrf = (s: DesktopMachineState): string | null =>
  s.session.phase === 'starting' || s.session.phase === 'connecting'
    || s.session.phase === 'ready' || s.session.phase === 'watching'
    ? s.session.boundCsrf
    : null;
export const currentSharedRun = (s: DesktopMachineState): string | null =>
  s.session.phase === 'ready' ? s.session.sharedRun : null;
export const isTaking = (s: DesktopMachineState): boolean =>
  s.takeControl.kind === 'taking';

export type DesktopEvent =
  | {type: 'OPEN_START'}
  | {type: 'OPEN_PROGRESS'; status: string}
  | {type: 'OPEN_AUTHORIZED'; epoch: number; csrf: string}
  | {type: 'OPEN_TICKET_ISSUED'; epoch: number}
  | {type: 'OPEN_DISPLAY_CONNECTING'; epoch: number}
  | {type: 'OPEN_FAILED'; epoch: number; status: string; error: string; phase: 'unavailable' | 'busy' | 'failed'}
  | {type: 'WATCH_START'}
  | {type: 'WATCH_SET_AUTO'; value: boolean}
  | {type: 'WATCH_SET_BROWSER_USED'; value: boolean}
  | {type: 'WATCH_SET_CSRF'; csrf: string | null}
  | {type: 'WATCH_SET_AGENT'; key: string | null; name: string | null; current: boolean}
  | {type: 'WATCH_POLLED'; watchState: string; activeRun: string | null; mode: 'interactive' | 'automated' | null;
      generation: unknown; status?: string; note?: string; phase?: 'off' | 'watching'}
  | {type: 'WATCH_POLL_FAILED'}
  | {type: 'TRANSPORT_READY'; epoch: number; status: string; note: string}
  | {type: 'INPUT_LOCK'; epoch: number; held: boolean; run: string | null; status: string; note: string}
  | {type: 'RELEASE_START'; status: string}
  | {type: 'RELEASE_FINISHED'; epoch: number; reason: string; outcome: 'off' | 'ended'}
  | {type: 'RELEASE_UNCONFIRMED'; epoch: number; status: string; error?: string}
  | {type: 'TAKE_ARM'; run: string; until: number; note: string}
  | {type: 'TAKE_START'; run: string; status: string; note?: string}
  | {type: 'TAKE_END'; run: string}
  | {type: 'ANNOUNCE'; status: string; phase?: DesktopPhase}
  | {type: 'NOTE'; note: string}
  | {type: 'FAILURE'; error: string}
  | {type: 'CLEAR_FAILURE'}
  | {type: 'CAPTION'; caption: string};

export function desktopReducer(state: DesktopMachineState, event: DesktopEvent): DesktopMachineState {
  switch (event.type) {
    case 'OPEN_START': {
      const unconfirmedRelease = state.session.phase === 'releasing' && Boolean(state.session.unconfirmed);
      if (!canTransition(state.session.phase, 'starting') && !unconfirmedRelease) return state;
      return {
        ...state,
        epoch: state.epoch + 1,
        session: {phase: 'starting', epoch: state.epoch + 1, boundCsrf: null, ticketIssued: false},
        watch: {...state.watch, botAvailable: false},
        error: '',
        displayFailed: false,
      };
    }
    case 'OPEN_PROGRESS':
      if (state.session.phase !== 'starting') return state;
      return {...state, status: event.status};
    case 'OPEN_AUTHORIZED':
      if (state.session.phase !== 'starting' || state.session.epoch !== event.epoch) return state;
      return {...state, session: {...state.session, boundCsrf: event.csrf}};
    case 'OPEN_TICKET_ISSUED':
      if (state.session.phase !== 'starting' || state.session.epoch !== event.epoch) return state;
      return {...state, session: {...state.session, ticketIssued: true}};
    case 'OPEN_DISPLAY_CONNECTING': {
      if (state.session.phase !== 'starting' || state.session.epoch !== event.epoch || !state.session.boundCsrf) return state;
      if (!canTransition(state.session.phase, 'connecting')) return state;
      return {
        ...state,
        session: {
          phase: 'connecting',
          epoch: event.epoch,
          mode: 'interactive',
          boundCsrf: state.session.boundCsrf,
          ticketIssued: state.session.ticketIssued,
        },
        status: 'Connecting display…',
      };
    }
    case 'OPEN_FAILED': {
      if (state.epoch !== event.epoch || !canTransition(state.session.phase, event.phase)) return state;
      const session: DesktopSession = event.phase === 'unavailable'
        ? {phase: 'unavailable'}
        : event.phase === 'busy'
          ? {phase: 'busy'}
          : {phase: 'failed'};
      return {
        ...state,
        session,
        error: event.error,
        displayFailed: false,
        status: event.status,
        note: '',
        shortcuts: false,
      };
    }
    case 'WATCH_START': {
      const unconfirmedRelease = state.session.phase === 'releasing' && Boolean(state.session.unconfirmed);
      if (!state.watch.watchCsrf || (!canTransition(state.session.phase, 'connecting') && !unconfirmedRelease)) return state;
      const epoch = state.epoch + 1;
      return {
        ...state,
        epoch,
        session: {
          phase: 'connecting',
          epoch,
          mode: 'watching',
          boundCsrf: state.watch.watchCsrf,
          ticketIssued: false,
        },
        error: '',
        displayFailed: false,
        status: 'Connecting to your computer screen…',
        note: 'Watching only. This is the agent’s computer as it is now, including windows earlier turns left open. Nothing you press reaches it until you take control.',
      };
    }
    case 'WATCH_SET_AUTO':
      if (state.watch.autoWatch === event.value) return state;
      return {...state, watch: {...state.watch, autoWatch: event.value}};
    case 'WATCH_SET_BROWSER_USED':
      if (state.watch.browserUsed === event.value) return state;
      return {...state, watch: {...state.watch, browserUsed: event.value}};
    case 'WATCH_SET_CSRF':
      if (state.watch.watchCsrf === event.csrf) return state;
      return {...state, watch: {...state.watch, watchCsrf: event.csrf}};
    case 'WATCH_SET_AGENT':
      return {
        ...state,
        watch: {
          ...state.watch,
          runAgentFor: event.key,
          runAgentName: event.name,
          runAgentCurrent: event.current,
        },
      };
    case 'WATCH_POLLED': {
      const nextGeneration = event.generation !== null && event.generation !== state.watch.watchedGeneration;
      const watch: WatchTracker = {
        ...state.watch,
        watchState: event.watchState,
        activeRun: event.activeRun,
        watchedMode: event.mode,
        watchedGeneration: nextGeneration ? event.generation : state.watch.watchedGeneration,
        autoWatch: nextGeneration ? true : state.watch.autoWatch,
        botAvailable: event.watchState !== 'idle',
      };
      let session = state.session;
      let displayFailed = state.displayFailed;
      if (event.phase === 'off' && canTransition(state.session.phase, 'off')) {
        session = {phase: 'off'};
        displayFailed = false;
      }
      // Leave connecting -> watching strictly to TRANSPORT_READY so ready status/note are never dropped.
      return {
        ...state,
        session,
        displayFailed,
        watch,
        ...(event.status !== undefined ? {status: event.status} : {}),
        ...(event.note !== undefined ? {note: event.note} : {}),
      };
    }
    case 'WATCH_POLL_FAILED':
      return {
        ...state,
        watch: {...state.watch, watchCsrf: null, watchState: '', botAvailable: false},
      };
    case 'TRANSPORT_READY': {
      if (state.epoch !== event.epoch || state.session.phase !== 'connecting') return state;
      if (state.session.mode === 'watching') {
        if (!canTransition(state.session.phase, 'watching')) return state;
        return {
          ...state,
          session: {phase: 'watching', epoch: event.epoch, boundCsrf: state.session.boundCsrf},
          status: event.status,
          note: event.note,
          displayFailed: false,
        };
      }
      if (!canTransition(state.session.phase, 'ready')) return state;
      return {
        ...state,
        session: {
          phase: 'ready',
          epoch: event.epoch,
          boundCsrf: state.session.boundCsrf,
          sharedRun: state.session.sharedRun ?? null,
        },
        status: event.status,
        note: event.note,
        displayFailed: false,
        shortcuts: true,
      };
    }
    case 'INPUT_LOCK':
      if (state.epoch !== event.epoch) return state;
      if (state.session.phase !== 'ready'
          && !(state.session.phase === 'connecting' && state.session.mode === 'interactive')) {
        return state;
      }
      return {
        ...state,
        session: {...state.session, sharedRun: event.held && event.run ? event.run : null},
        status: event.status,
        note: event.note,
      };
    case 'RELEASE_START': {
      if (!canTransition(state.session.phase, 'releasing')) return state;
      const epoch = state.epoch + 1;
      const wasWatching = isWatching(state);
      return {
        ...state,
        epoch,
        session: {phase: 'releasing', epoch, wasWatching},
        status: event.status,
        displayFailed: false,
        shortcuts: false,
      };
    }
    case 'RELEASE_FINISHED': {
      if (state.epoch !== event.epoch || state.session.phase !== 'releasing') return state;
      if (!canTransition(state.session.phase, event.outcome)) return state;
      const session: DesktopSession = event.outcome === 'off'
        ? {phase: 'off'}
        : {phase: 'ended', reason: event.reason};
      return {
        ...state,
        session,
        status: event.reason,
        displayFailed: false,
        shortcuts: false,
      };
    }
    case 'RELEASE_UNCONFIRMED': {
      if (state.epoch !== event.epoch || state.session.phase !== 'releasing') return state;
      return {
        ...state,
        session: {...state.session, unconfirmed: true},
        status: event.status,
        ...(event.error !== undefined ? {error: event.error} : {}),
        shortcuts: false,
      };
    }
    case 'TAKE_ARM':
      return {
        ...state,
        takeControl: {kind: 'armed', run: event.run, until: event.until},
        note: event.note,
      };
    case 'TAKE_START':
      return {
        ...state,
        takeControl: {kind: 'taking', run: event.run},
        status: event.status,
        ...(event.note !== undefined ? {note: event.note} : {}),
      };
    case 'TAKE_END':
      if (state.takeControl.kind !== 'taking' || state.takeControl.run !== event.run) return state;
      return {...state, takeControl: {kind: 'idle'}};
    case 'ANNOUNCE': {
      if (!event.phase || event.phase === state.session.phase) {
        return {...state, status: event.status};
      }
      if (!canTransition(state.session.phase, event.phase)) {
        return {...state, status: event.status};
      }
      let session = state.session;
      if (event.phase === 'off') session = {phase: 'off'};
      else if (event.phase === 'ended') session = {phase: 'ended', reason: event.status};
      else if (event.phase === 'failed') session = {phase: 'failed'};
      else if (event.phase === 'busy') session = {phase: 'busy'};
      else if (event.phase === 'unavailable') session = {phase: 'unavailable'};
      const nonLive = session.phase === 'off' || session.phase === 'ended'
        || session.phase === 'failed' || session.phase === 'busy' || session.phase === 'unavailable';
      return {...state, session, status: event.status, ...(nonLive ? {displayFailed: false} : {})};
    }
    case 'NOTE':
      if (state.note === event.note) return state;
      return {...state, note: event.note};
    case 'FAILURE': {
      // Preserve live session state (boundCsrf, epoch, mode) on transport errors so Release and close
      // handling keep working; report 'failed' via the displayFailed overlay instead.
      const live = state.session.phase === 'connecting' || state.session.phase === 'ready'
        || state.session.phase === 'watching' || state.session.phase === 'releasing';
      if (live) {
        return {...state, error: event.error, displayFailed: true};
      }
      if (!canTransition(state.session.phase, 'failed')) {
        return {...state, error: event.error, displayFailed: true};
      }
      return {...state, session: {phase: 'failed'}, error: event.error, displayFailed: false};
    }
    case 'CLEAR_FAILURE':
      if (!state.error && !state.displayFailed) return state;
      return {...state, error: '', displayFailed: false};
    case 'CAPTION':
      if (state.caption === event.caption) return state;
      return {...state, caption: event.caption};
  }
}

export function deriveDesktopControls(state: DesktopMachineState): DesktopControlsState {
  const {phase} = state.session;
  const idleOrDone = phase === 'off' || phase === 'ended' || phase === 'busy' || phase === 'failed';
  const unconfirmedRelease = phase === 'releasing' && Boolean(state.session.unconfirmed);
  const canOpen = state.available && (idleOrDone || unconfirmedRelease);
  const hasWatchCsrf = state.watch.watchCsrf !== null;
  const canWatch = hasWatchCsrf && state.watch.watchState === 'available' && (idleOrDone || unconfirmedRelease);
  const canHide = phase === 'watching';
  const taking = state.takeControl.kind === 'taking';
  const canTake = taking
    ? false
    : phase === 'ready'
      ? Boolean(state.session.sharedRun)
      : state.watch.botAvailable && Boolean(state.watch.activeRun);
  const canUse = taking || phase === 'starting' || phase === 'ready'
    || (phase === 'connecting' && state.session.mode === 'interactive')
    || phase === 'releasing'
    || !hasWatchCsrf
    ? false
    : state.watch.botAvailable && !state.watch.activeRun && state.watch.watchState !== 'starting';

  return {
    caption: state.caption,
    status: state.status,
    note: state.note,
    error: state.error,
    phase: state.displayFailed ? 'failed' : phase,
    canOpen,
    canWatch,
    canHide,
    botAvailable: state.watch.botAvailable,
    canTake,
    canUse,
    shortcuts: state.shortcuts,
  };
}
