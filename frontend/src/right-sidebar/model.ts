/* Pure right-sidebar state machine, derived selectors, and invariants.
 * Single source of truth for the docked right panel (Computer / Room / Assistant) and
 * slide-over overlay drawers (Alerts / Connections) — zero DOM or React side effects. */
import type {PanelDetail, PanelView} from '../assistant-about';

export type RightSidebarOverlay = 'alerts' | 'connectors';
export type RightSidebarDockKind = 'computer' | 'assistant' | 'room';
export type RightSidebarSurface = RightSidebarOverlay | RightSidebarDockKind | null;
export type RightSidebarDockPreference = 'auto' | 'open' | 'closed';
export type PanelState = '' | 'panel-hidden' | 'panel-shown';

export const RIGHT_SIDEBAR_OVERLAYS: readonly RightSidebarOverlay[] = ['alerts', 'connectors'];

export function isRightSidebarOverlay(value: string | null | undefined): value is RightSidebarOverlay {
  return value === 'alerts' || value === 'connectors';
}

export type RightSidebarContext = {
  readonly simple: boolean;
  readonly phone: boolean;
  readonly desktopInPane: boolean;
  readonly roomOpen: boolean;
  readonly extensionAssistantOpen: boolean;
  readonly alertsAvailable: boolean;
  readonly narrowPanel?: boolean;
  readonly splitApp?: boolean;
  readonly popout?: boolean;
};

export const INITIAL_RIGHT_SIDEBAR_CONTEXT: RightSidebarContext = {
  simple: false,
  phone: false,
  desktopInPane: false,
  roomOpen: false,
  extensionAssistantOpen: false,
  alertsAvailable: false,
  narrowPanel: false,
  splitApp: false,
  popout: false,
};

export type RightSidebarState = {
  readonly overlay: RightSidebarOverlay | null;
  readonly dockPreference: RightSidebarDockPreference;
  readonly simpleDockOpen: boolean;
  readonly openAssistants: readonly string[];
  readonly assistantView: PanelView;
  readonly screenExpanded: boolean;
  readonly manageComputerOpen: boolean;
  readonly computerPulse: number;
  readonly panelWidth: number | null;
  readonly context: RightSidebarContext;
};

export type DerivedRightSidebar = {
  readonly assistantOpen: boolean;
  readonly dockKind: RightSidebarDockKind;
  readonly activeOverlay: RightSidebarOverlay | null;
  readonly alertsOpen: boolean;
  readonly connectorsOpen: boolean;
  readonly anyOverlayOpen: boolean;
  readonly activeSurface: RightSidebarSurface;
  readonly panelClass: PanelState;
  readonly dockVisible: boolean;
  readonly sidePanelVisible: boolean;
};

export function createInitialRightSidebarState(overrides: Partial<RightSidebarState> = {}): RightSidebarState {
  const context: RightSidebarContext = {
    ...INITIAL_RIGHT_SIDEBAR_CONTEXT,
    ...overrides.context,
  };
  const requestedOverlay = overrides.overlay ?? null;
  const overlay = requestedOverlay === 'alerts' && !context.alertsAvailable ? null : requestedOverlay;
  return {
    overlay,
    dockPreference: overrides.dockPreference ?? 'auto',
    simpleDockOpen: overrides.simpleDockOpen ?? false,
    openAssistants: overrides.openAssistants ?? [],
    assistantView: overrides.assistantView ?? 'about',
    screenExpanded: overrides.screenExpanded ?? false,
    manageComputerOpen: overrides.manageComputerOpen ?? false,
    computerPulse: overrides.computerPulse ?? 0,
    panelWidth: overrides.panelWidth ?? null,
    context,
  };
}

export function deriveRightSidebar(state: RightSidebarState): DerivedRightSidebar {
  const assistantOpen = state.openAssistants.length > 0;
  const dockKind: RightSidebarDockKind = state.context.roomOpen
    ? 'room'
    : (assistantOpen || state.context.extensionAssistantOpen)
      ? 'assistant'
      : 'computer';
  const activeOverlay = state.overlay;
  const alertsOpen = activeOverlay === 'alerts';
  const connectorsOpen = activeOverlay === 'connectors';
  const anyOverlayOpen = activeOverlay !== null;

  let panelClass: PanelState;
  let dockVisible: boolean;
  if (anyOverlayOpen) {
    // Enforce strict XOR: docked #panel is always hidden while an overlay drawer is open.
    // Split desktop-in-pane CSS still keeps the live desktop iframe alive when .panel-shown is absent.
    panelClass = 'panel-hidden';
    dockVisible = false;
  } else if (state.context.simple) {
    panelClass = state.simpleDockOpen ? 'panel-shown' : 'panel-hidden';
    dockVisible = state.simpleDockOpen;
  } else {
    panelClass = state.dockPreference === 'open'
      ? 'panel-shown'
      : state.dockPreference === 'closed'
        ? 'panel-hidden'
        : '';
    dockVisible = state.dockPreference === 'open'
      || (state.dockPreference === 'auto' && !state.context.phone && !state.context.desktopInPane);
  }

  const activeSurface: RightSidebarSurface = activeOverlay ?? (dockVisible ? dockKind : null);
  const sidePanelVisible = dockVisible
    && !state.context.popout
    && !(state.context.narrowPanel && panelClass !== 'panel-shown')
    && !(state.context.splitApp && !state.context.roomOpen && panelClass !== 'panel-shown');

  return {
    assistantOpen,
    dockKind,
    activeOverlay,
    alertsOpen,
    connectorsOpen,
    anyOverlayOpen,
    activeSurface,
    panelClass,
    dockVisible,
    sidePanelVisible,
  };
}

export type RightSidebarAction =
  | {readonly type: 'SYNC_CONTEXT'; readonly context: RightSidebarContext}
  | {readonly type: 'OPEN_OVERLAY'; readonly overlay: RightSidebarOverlay}
  | {readonly type: 'TOGGLE_OVERLAY'; readonly overlay: RightSidebarOverlay}
  | {readonly type: 'CLOSE_OVERLAY'}
  | {readonly type: 'OPEN_COMPUTER'; readonly pulse?: boolean}
  | {readonly type: 'SHOW_DOCK'}
  | {readonly type: 'HIDE_DOCK'}
  | {readonly type: 'SET_SCREEN_EXPANDED'; readonly expanded: boolean}
  | {readonly type: 'SET_MANAGE_COMPUTER'; readonly open: boolean}
  | {readonly type: 'SET_PANEL_WIDTH'; readonly width: number | null}
  | {readonly type: 'ASSISTANT_PANEL_EVENT'; readonly detail: PanelDetail}
  | {readonly type: 'SET_ASSISTANT_VIEW'; readonly view: PanelView}
  | {readonly type: 'RESET'; readonly overrides?: Partial<RightSidebarState>};

function sameContext(a: RightSidebarContext, b: RightSidebarContext): boolean {
  return a.simple === b.simple
    && a.phone === b.phone
    && a.desktopInPane === b.desktopInPane
    && a.roomOpen === b.roomOpen
    && a.extensionAssistantOpen === b.extensionAssistantOpen
    && a.alertsAvailable === b.alertsAvailable
    && Boolean(a.narrowPanel) === Boolean(b.narrowPanel)
    && Boolean(a.splitApp) === Boolean(b.splitApp)
    && Boolean(a.popout) === Boolean(b.popout);
}

function openOverlayState(state: RightSidebarState, overlay: RightSidebarOverlay): RightSidebarState {
  if (overlay === 'alerts' && !state.context.alertsAvailable) return state;
  const simpleDockOpen = state.context.simple ? false : state.simpleDockOpen;
  const dockPreference: RightSidebarDockPreference = !state.context.simple && state.dockPreference === 'open'
    ? 'auto'
    : state.dockPreference;
  if (state.overlay === overlay
      && !state.screenExpanded
      && state.simpleDockOpen === simpleDockOpen
      && state.dockPreference === dockPreference) {
    return state;
  }
  return {
    ...state,
    overlay,
    screenExpanded: false,
    simpleDockOpen,
    dockPreference,
  };
}

export function rightSidebarReducer(state: RightSidebarState, action: RightSidebarAction): RightSidebarState {
  switch (action.type) {
    case 'SYNC_CONTEXT': {
      if (sameContext(state.context, action.context)) return state;
      const enteredDesktopInPane = !state.context.desktopInPane && action.context.desktopInPane;
      const overlay = state.overlay === 'alerts' && !action.context.alertsAvailable ? null : state.overlay;
      const simpleDockOpen = enteredDesktopInPane && action.context.simple ? false : state.simpleDockOpen;
      const dockPreference: RightSidebarDockPreference = enteredDesktopInPane && !action.context.simple && state.dockPreference === 'open'
        ? 'auto'
        : state.dockPreference;
      return {
        ...state,
        context: action.context,
        overlay,
        simpleDockOpen,
        dockPreference,
      };
    }
    case 'OPEN_OVERLAY':
      return openOverlayState(state, action.overlay);
    case 'TOGGLE_OVERLAY':
      if (state.overlay === action.overlay) return {...state, overlay: null};
      return openOverlayState(state, action.overlay);
    case 'CLOSE_OVERLAY':
      return state.overlay === null ? state : {...state, overlay: null};
    case 'OPEN_COMPUTER': {
      const shouldOpen = !state.context.desktopInPane || !action.pulse;
      const simpleDockOpen = shouldOpen && state.context.simple ? true : state.simpleDockOpen;
      const dockPreference: RightSidebarDockPreference = shouldOpen && !state.context.simple
        ? 'open'
        : state.dockPreference;
      const computerPulse = action.pulse ? state.computerPulse + 1 : state.computerPulse;
      if (state.overlay === null
          && state.simpleDockOpen === simpleDockOpen
          && state.dockPreference === dockPreference
          && state.computerPulse === computerPulse) {
        return state;
      }
      return {
        ...state,
        overlay: null,
        simpleDockOpen,
        dockPreference,
        computerPulse,
      };
    }
    case 'SHOW_DOCK': {
      const simpleDockOpen = state.context.simple ? true : state.simpleDockOpen;
      const dockPreference: RightSidebarDockPreference = state.context.simple ? state.dockPreference : 'open';
      if (state.overlay === null && state.simpleDockOpen === simpleDockOpen && state.dockPreference === dockPreference) {
        return state;
      }
      return {...state, overlay: null, simpleDockOpen, dockPreference};
    }
    case 'HIDE_DOCK': {
      const simpleDockOpen = state.context.simple ? false : state.simpleDockOpen;
      const dockPreference: RightSidebarDockPreference = state.context.simple ? state.dockPreference : 'closed';
      if (state.simpleDockOpen === simpleDockOpen && state.dockPreference === dockPreference && !state.screenExpanded) {
        return state;
      }
      return {...state, simpleDockOpen, dockPreference, screenExpanded: false};
    }
    case 'SET_SCREEN_EXPANDED':
      return state.screenExpanded === action.expanded ? state : {...state, screenExpanded: action.expanded};
    case 'SET_MANAGE_COMPUTER':
      return state.manageComputerOpen === action.open ? state : {...state, manageComputerOpen: action.open};
    case 'SET_PANEL_WIDTH':
      return state.panelWidth === action.width ? state : {...state, panelWidth: action.width};
    case 'ASSISTANT_PANEL_EVENT': {
      const {detail} = action;
      const openAssistants = detail.assistant && detail.open !== undefined
        ? (detail.open
          ? [...state.openAssistants.filter(item => item !== detail.assistant), detail.assistant]
          : state.openAssistants.filter(item => item !== detail.assistant))
        : state.openAssistants;
      const assistantView: PanelView = openAssistants.length === 0
        ? 'about'
        : detail.view ?? state.assistantView;
      let overlay = state.overlay;
      let simpleDockOpen = state.simpleDockOpen;
      let dockPreference = state.dockPreference;
      let screenExpanded = state.screenExpanded;
      if (detail.show) {
        overlay = null;
        if (state.context.simple) simpleDockOpen = true;
        else dockPreference = 'open';
      } else if (detail.hide && state.context.phone) {
        if (state.context.simple) simpleDockOpen = false;
        else dockPreference = 'closed';
        screenExpanded = false;
      }
      if (openAssistants === state.openAssistants
          && assistantView === state.assistantView
          && overlay === state.overlay
          && simpleDockOpen === state.simpleDockOpen
          && dockPreference === state.dockPreference
          && screenExpanded === state.screenExpanded) {
        return state;
      }
      return {
        ...state,
        openAssistants,
        assistantView,
        overlay,
        simpleDockOpen,
        dockPreference,
        screenExpanded,
      };
    }
    case 'SET_ASSISTANT_VIEW':
      return state.assistantView === action.view ? state : {...state, assistantView: action.view};
    case 'RESET':
      return createInitialRightSidebarState(action.overrides);
  }
}
