/* Pure sidebar state machine, drawer classification, derived selectors, and resource descriptors.
 * Single source of truth for top strip panel views and menu destinations — zero DOM or React side effects. */
import type {Bootstrap} from '../app-types';
import type {ResolvedDrawer, ResolvedRailTab} from '../app/shell';
import type {NavIconDrawn, NavIconName} from '../nav-icons';
import type {RightSidebarOverlay} from '../right-sidebar/model';
import type {Drawer, Tab} from '../route';

const PEOPLE_TABS: readonly string[] = ['people', 'groups'];
function shownAdminTab(tabs: string[], fallback: string, exclude: readonly string[] = []) {
  const excluded = (name: string) => PEOPLE_TABS.includes(name) || exclude.includes(name);
  return !excluded(fallback) ? fallback : tabs.find(name => !excluded(name)) || fallback;
}

export type RailView = 'bots' | 'rooms' | 'files';
export type RailSection = 'rooms' | 'menu' | 'list';
export type RailPanelMode = 'expanded' | 'collapsed' | 'peeking';
export type SidebarGroup = 'work' | 'company';
export type DestinationPresentation = 'embedded-page' | 'overlay-drawer';
export type DrawerClassification = DestinationPresentation | 'modal' | null;

export const RAIL_VIEWS: readonly RailView[] = ['bots', 'rooms', 'files'];
export const RAIL_SECTIONS: readonly RailSection[] = ['rooms', 'menu', 'list'];
/** Below this viewport height the lower menu starts compact unless the viewer chose otherwise. */
export const SHORT_WINDOW = 760;

export function classifyDrawer(drawer: Drawer | null, extensionDrawerIds: readonly string[]): DrawerClassification {
  if (!drawer) return null;
  if (drawer === 'settings' || drawer === 'activity' || drawer === 'apps' || drawer === 'library' || drawer === 'routines' || extensionDrawerIds.includes(drawer)) {
    return 'embedded-page';
  }
  if (drawer === 'connectors' || drawer === 'alerts') return 'overlay-drawer';
  return 'modal';
}

export const railToggleTip = (section: RailSection, collapsed: boolean, flyout = false) =>
  section === 'rooms' ? (collapsed ? 'Show rooms' : 'Hide rooms')
    : section === 'list' ? (flyout ? 'Close (Esc)' : collapsed ? 'Show the list (Ctrl+\\)' : 'Hide the list (Ctrl+\\)')
      : (collapsed ? 'Make the menu larger' : 'Make the menu smaller');

export type SidebarFoldContext = {
  readonly splitPanes: boolean;
  readonly embeddedPage: boolean;
  readonly activeDestination: boolean;
  readonly phone: boolean;
};

export const INITIAL_SIDEBAR_CONTEXT: SidebarFoldContext = {
  splitPanes: false,
  embeddedPage: false,
  activeDestination: false,
  phone: false,
};

export type SidebarState = {
  readonly view: RailView;
  readonly userListCollapsed: boolean;
  readonly roomsSectionCollapsed: boolean;
  readonly menuSectionCollapsed: boolean;
  readonly peeking: boolean;
  readonly context: SidebarFoldContext;
};

export type DerivedSidebar = {
  readonly contextFolded: boolean;
  readonly folded: boolean;
  readonly panelMode: RailPanelMode;
  readonly panelVisible: boolean;
  readonly resizesEmbeddedPage: boolean;
  readonly suppressListSelection: boolean;
};

export function createInitialSidebarState(overrides: Partial<SidebarState> = {}): SidebarState {
  const base: SidebarState = {
    view: 'bots',
    userListCollapsed: false,
    roomsSectionCollapsed: false,
    menuSectionCollapsed: false,
    peeking: false,
    context: INITIAL_SIDEBAR_CONTEXT,
    ...overrides,
  };
  return deriveSidebar(base).folded ? base : {...base, peeking: false};
}

export function deriveSidebar(state: SidebarState): DerivedSidebar {
  const contextFolded = !state.context.phone && (state.context.splitPanes || state.context.embeddedPage);
  const folded = state.userListCollapsed || contextFolded;
  const panelMode: RailPanelMode = !folded ? 'expanded' : state.peeking ? 'peeking' : 'collapsed';
  return {
    contextFolded,
    folded,
    panelMode,
    panelVisible: panelMode !== 'collapsed',
    resizesEmbeddedPage: state.context.embeddedPage && panelMode === 'peeking',
    suppressListSelection: state.context.activeDestination,
  };
}

export type SidebarAction =
  | {readonly type: 'SYNC_CONTEXT'; readonly context: SidebarFoldContext}
  | {readonly type: 'TOGGLE_STRIP_VIEW'; readonly view: RailView}
  | {readonly type: 'SELECT_VIEW'; readonly view: RailView; readonly openPanel?: boolean}
  | {readonly type: 'CLOSE_PANEL'}
  | {readonly type: 'TOGGLE_LIST_FOLD'}
  | {readonly type: 'SET_LIST_COLLAPSED'; readonly collapsed: boolean}
  | {readonly type: 'SET_PEEKING'; readonly open: boolean}
  | {readonly type: 'TOGGLE_SECTION'; readonly section: 'rooms' | 'menu'}
  | {readonly type: 'SET_SECTION_COLLAPSED'; readonly section: 'rooms' | 'menu'; readonly collapsed: boolean}
  | {readonly type: 'SET_MENU_DEFAULT'; readonly collapsed: boolean};

function sameContext(a: SidebarFoldContext, b: SidebarFoldContext): boolean {
  return a.splitPanes === b.splitPanes
    && a.embeddedPage === b.embeddedPage
    && a.activeDestination === b.activeDestination
    && a.phone === b.phone;
}

export function sidebarReducer(state: SidebarState, action: SidebarAction): SidebarState {
  const derived = deriveSidebar(state);
  switch (action.type) {
    case 'SYNC_CONTEXT': {
      if (sameContext(state.context, action.context)) return state;
      const enteredEmbedded = !state.context.embeddedPage && action.context.embeddedPage;
      const nextBase: SidebarState = {...state, context: action.context};
      const nextFolded = deriveSidebar(nextBase).folded;
      const nextPeeking = !nextFolded || enteredEmbedded ? false : state.peeking;
      return nextPeeking === state.peeking ? nextBase : {...nextBase, peeking: nextPeeking};
    }
    case 'TOGGLE_STRIP_VIEW': {
      if (derived.panelVisible && state.view === action.view) {
        return derived.folded ? {...state, peeking: false} : {...state, userListCollapsed: true, peeking: false};
      }
      if (derived.contextFolded) {
        return {...state, view: action.view, peeking: true};
      }
      return {...state, view: action.view, userListCollapsed: false, peeking: false};
    }
    case 'SELECT_VIEW': {
      if (!action.openPanel) {
        return state.view === action.view ? state : {...state, view: action.view};
      }
      if (derived.contextFolded) {
        return state.view === action.view && state.peeking ? state : {...state, view: action.view, peeking: true};
      }
      if (state.view === action.view && !state.userListCollapsed && !state.peeking) return state;
      return {...state, view: action.view, userListCollapsed: false, peeking: false};
    }
    case 'CLOSE_PANEL': {
      if (state.peeking || derived.contextFolded) {
        return state.peeking ? {...state, peeking: false} : state;
      }
      return state.userListCollapsed ? state : {...state, userListCollapsed: true, peeking: false};
    }
    case 'TOGGLE_LIST_FOLD': {
      if (derived.contextFolded) {
        return {...state, peeking: !state.peeking};
      }
      return {...state, userListCollapsed: !state.userListCollapsed, peeking: false};
    }
    case 'SET_LIST_COLLAPSED': {
      if (state.userListCollapsed === action.collapsed && !state.peeking) return state;
      return {...state, userListCollapsed: action.collapsed, peeking: false};
    }
    case 'SET_PEEKING': {
      const next = action.open && derived.folded;
      return state.peeking === next ? state : {...state, peeking: next};
    }
    case 'TOGGLE_SECTION': {
      if (action.section === 'rooms') return {...state, roomsSectionCollapsed: !state.roomsSectionCollapsed};
      return {...state, menuSectionCollapsed: !state.menuSectionCollapsed};
    }
    case 'SET_SECTION_COLLAPSED': {
      if (action.section === 'rooms') {
        return state.roomsSectionCollapsed === action.collapsed ? state : {...state, roomsSectionCollapsed: action.collapsed};
      }
      return state.menuSectionCollapsed === action.collapsed ? state : {...state, menuSectionCollapsed: action.collapsed};
    }
    case 'SET_MENU_DEFAULT': {
      return state.menuSectionCollapsed === action.collapsed ? state : {...state, menuSectionCollapsed: action.collapsed};
    }
  }
}

export type SidebarPanelItem = {
  readonly id: RailView;
  readonly buttonId?: string;
  readonly label: string;
  readonly pressed: boolean;
  readonly current: boolean;
};

export function resolveSidebarPanelItems({
  rooms,
  files,
  menuFolds,
  activeView,
  panelVisible,
  activeDestination,
  mainWorkspaceView,
}: {
  rooms: boolean;
  files: boolean;
  menuFolds: boolean;
  activeView: RailView;
  panelVisible: boolean;
  activeDestination: boolean;
  mainWorkspaceView: 'bots' | 'rooms' | null;
}): SidebarPanelItem[] {
  const items: SidebarPanelItem[] = [
    {
      id: 'bots',
      label: 'Agents',
      pressed: panelVisible && activeView === 'bots',
      current: !activeDestination && !panelVisible && mainWorkspaceView === 'bots',
    },
  ];
  if (rooms) {
    items.push({
      id: 'rooms',
      label: 'Rooms',
      pressed: panelVisible && activeView === 'rooms',
      current: !activeDestination && !panelVisible && mainWorkspaceView === 'rooms',
    });
  }
  if (menuFolds && files) {
    items.push({
      id: 'files',
      buttonId: 'files-button',
      label: 'Files',
      pressed: panelVisible && activeView === 'files',
      current: !activeDestination && panelVisible && activeView === 'files',
    });
  }
  return items;
}

export type SidebarDestination = {
  readonly id: string;
  readonly buttonId: string;
  readonly drawer: Drawer;
  readonly targetTab?: Tab;
  readonly group: SidebarGroup;
  readonly presentation: DestinationPresentation;
  readonly label: string;
  readonly ariaLabel: string;
  readonly tooltip: string;
  readonly glyph: NavIconName | NavIconDrawn;
  readonly unreadCount?: number;
  readonly setupBadge?: boolean;
  readonly active: boolean;
  readonly inAdvancedMenu: boolean;
};

export function resolveSidebarDestinations({
  shell,
  member,
  simple,
  drawer,
  rightOverlay,
  peopleTabs,
  peoplePage,
  activeRailTab,
  companyTabs,
  companyTab,
  railTabs,
  drawers,
  alertUnread,
}: {
  shell: Bootstrap['shell'];
  member: Bootstrap['member'];
  simple: boolean;
  drawer: Drawer | null;
  rightOverlay?: RightSidebarOverlay | null;
  peopleTabs: Tab[];
  peoplePage: boolean;
  activeRailTab: Tab | null;
  companyTabs: Tab[];
  companyTab: Tab;
  railTabs: ResolvedRailTab[];
  drawers: ResolvedDrawer[];
  alertUnread: number;
}): SidebarDestination[] {
  const items: SidebarDestination[] = [];
  const inSimpleAdmin = Boolean(simple && shell.settings);
  if (shell.alerts && member) {
    const label = `Alerts${alertUnread ? ` · ${alertUnread} unread` : ''}`;
    items.push({
      id: 'alerts',
      buttonId: 'alerts-button',
      drawer: 'alerts',
      group: 'work',
      presentation: 'overlay-drawer',
      label: 'Alerts',
      ariaLabel: label,
      tooltip: label,
      glyph: 'alerts',
      unreadCount: alertUnread > 0 ? alertUnread : undefined,
      active: rightOverlay !== undefined ? rightOverlay === 'alerts' : drawer === 'alerts',
      inAdvancedMenu: false,
    });
  }
  items.push({
    id: 'connectors',
    buttonId: 'plugins-button',
    drawer: 'connectors',
    group: 'work',
    presentation: 'overlay-drawer',
    label: 'Connections',
    ariaLabel: 'Connections',
    tooltip: 'Connections',
    glyph: 'connections',
    active: rightOverlay !== undefined ? rightOverlay === 'connectors' : drawer === 'connectors',
    inAdvancedMenu: false,
  });
  if (member) {
    items.push({
      id: 'library',
      buttonId: 'library-button',
      drawer: 'library',
      group: 'work',
      presentation: 'embedded-page',
      label: 'Saved',
      ariaLabel: 'Saved',
      tooltip: 'Saved',
      glyph: 'star',
      active: drawer === 'library',
      inAdvancedMenu: false,
    });
  }
  if (member && shell.chat) {
    items.push({
      id: 'routines',
      buttonId: 'routines-button',
      drawer: 'routines',
      group: 'work',
      presentation: 'embedded-page',
      label: 'Routines',
      ariaLabel: 'Routines',
      tooltip: 'Routines',
      glyph: 'routines',
      active: drawer === 'routines',
      inAdvancedMenu: false,
    });
  }
  if (member) {
    items.push({
      id: 'apps',
      buttonId: 'apps-button',
      drawer: 'apps',
      group: 'company',
      presentation: 'embedded-page',
      label: 'Shared',
      ariaLabel: 'Shared',
      tooltip: 'Shared',
      glyph: 'shared',
      active: drawer === 'apps',
      inAdvancedMenu: inSimpleAdmin,
    });
  }
  if (shell.activity) {
    items.push({
      id: 'activity',
      buttonId: 'activity-button',
      drawer: 'activity',
      group: 'company',
      presentation: 'embedded-page',
      label: 'Activity',
      ariaLabel: 'Activity',
      tooltip: 'Activity',
      glyph: 'activity',
      active: drawer === 'activity',
      inAdvancedMenu: inSimpleAdmin,
    });
  }
  if (shell.settings && peopleTabs.length > 0) {
    items.push({
      id: 'people',
      buttonId: 'people-button',
      drawer: 'settings',
      targetTab: !peoplePage ? peopleTabs[0] : undefined,
      group: 'company',
      presentation: 'embedded-page',
      label: 'People',
      ariaLabel: 'People',
      tooltip: 'People',
      glyph: 'people',
      active: drawer === 'settings' && peoplePage,
      inAdvancedMenu: inSimpleAdmin,
    });
  }
  if (shell.settings) {
    for (const item of railTabs) {
      items.push({
        id: item.id,
        buttonId: `${item.id}-button`,
        drawer: 'settings',
        targetTab: item.id,
        group: 'company',
        presentation: 'embedded-page',
        label: item.title,
        ariaLabel: item.title,
        tooltip: item.title,
        glyph: item.glyph,
        active: drawer === 'settings' && activeRailTab === item.id,
        inAdvancedMenu: inSimpleAdmin,
      });
    }
  }
  for (const item of drawers) {
    items.push({
      id: item.id,
      buttonId: `${item.id}-button`,
      drawer: item.id,
      group: 'company',
      presentation: 'embedded-page',
      label: item.title,
      ariaLabel: item.title,
      tooltip: item.title,
      glyph: item.glyph,
      active: drawer === item.id,
      inAdvancedMenu: inSimpleAdmin,
    });
  }
  if (shell.settings) {
    const adminTab = peoplePage || activeRailTab
      ? (shownAdminTab(companyTabs, companyTab, railTabs.map(item => item.id)) as Tab)
      : undefined;
    items.push({
      id: 'settings',
      buttonId: 'settings-button',
      drawer: 'settings',
      targetTab: adminTab,
      group: 'company',
      presentation: 'embedded-page',
      label: 'Admin',
      ariaLabel: 'Admin',
      tooltip: 'Admin',
      glyph: 'admin',
      setupBadge: companyTabs.includes('overview'),
      active: drawer === 'settings' && !peoplePage && !activeRailTab,
      inAdvancedMenu: false,
    });
  }
  return items;
}

export function resolveBackTarget({roomOpen, filesRail}: {roomOpen: boolean; filesRail: boolean}): {
  label: 'Rooms' | 'Files' | 'Agents';
  ariaLabel: 'Back to rooms' | 'Back to files' | 'Back to agents';
} {
  if (roomOpen) return {label: 'Rooms', ariaLabel: 'Back to rooms'};
  if (filesRail) return {label: 'Files', ariaLabel: 'Back to files'};
  return {label: 'Agents', ariaLabel: 'Back to agents'};
}
