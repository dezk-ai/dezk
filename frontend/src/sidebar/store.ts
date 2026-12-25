/* Centralized sidebar store: single state instance, deterministic DOM projection, persistence, and global handlers. */
import {useSyncExternalStore} from 'react';
import {
  createInitialSidebarState,
  deriveSidebar,
  RAIL_SECTIONS,
  RAIL_VIEWS,
  railToggleTip,
  SHORT_WINDOW,
  sidebarReducer,
  type DerivedSidebar,
  type RailSection,
  type RailView,
  type SidebarAction,
  type SidebarState,
} from './model';

export type SidebarSnapshot = {
  readonly state: SidebarState;
  readonly derived: DerivedSidebar;
};

const storageKey = (section: RailSection) => `ap.rail.${section}`;

function readStoredSection(section: RailSection): boolean | null {
  if (typeof localStorage === 'undefined') return null;
  try {
    const value = localStorage.getItem(storageKey(section));
    return value === 'collapsed' ? true : value === 'expanded' ? false : null;
  } catch {
    return null;
  }
}

function readStoredView(): RailView {
  if (typeof localStorage === 'undefined') return 'bots';
  try {
    const value = localStorage.getItem('ap.rail.view');
    return value && RAIL_VIEWS.includes(value as RailView) ? (value as RailView) : 'bots';
  } catch {
    return 'bots';
  }
}

function writeStorage(key: string, value: string) {
  if (typeof localStorage === 'undefined') return;
  try {
    localStorage.setItem(key, value);
  } catch {
    /* storage is optional */
  }
}

const storedMenu = readStoredSection('menu');
let userChoseMenu = storedMenu !== null;
let state: SidebarState = createInitialSidebarState({
  view: readStoredView(),
  userListCollapsed: readStoredSection('list') ?? false,
  roomsSectionCollapsed: readStoredSection('rooms') ?? false,
  menuSectionCollapsed: storedMenu ?? (typeof window !== 'undefined' && window.innerHeight < SHORT_WINDOW),
});
let snapshot: SidebarSnapshot = {state, derived: deriveSidebar(state)};
const listeners = new Set<() => void>();

export function projectSidebarToDom(current: SidebarState = state) {
  if (typeof document === 'undefined' || !document.documentElement) return;
  const derived = deriveSidebar(current);
  const root = document.documentElement;
  if (current.roomsSectionCollapsed) root.dataset.railRooms = 'collapsed'; else delete root.dataset.railRooms;
  if (current.userListCollapsed) root.dataset.railList = 'collapsed'; else delete root.dataset.railList;
  if (derived.contextFolded) root.dataset.railSplit = 'fold'; else delete root.dataset.railSplit;
  if (derived.panelMode === 'peeking') root.dataset.railFlyout = 'open'; else delete root.dataset.railFlyout;
  root.dataset.railMode = derived.panelMode;
  for (const section of RAIL_SECTIONS) {
    const collapsed = section === 'rooms'
      ? current.roomsSectionCollapsed
      : section === 'list'
        ? derived.folded
        : current.menuSectionCollapsed;
    for (const button of document.querySelectorAll<HTMLElement>(`[data-rail-toggle="${section}"]`)) {
      button.setAttribute('aria-expanded', String(!collapsed));
      button.dataset.railTooltip = railToggleTip(section, collapsed, section === 'list' && derived.panelMode === 'peeking');
    }
  }
}

function persistDiff(prev: SidebarState, next: SidebarState, action: SidebarAction) {
  if (action.type === 'SYNC_CONTEXT' || action.type === 'SET_MENU_DEFAULT' || action.type === 'SET_PEEKING') return;
  if (prev.view !== next.view) writeStorage('ap.rail.view', next.view);
  if (prev.userListCollapsed !== next.userListCollapsed) {
    writeStorage(storageKey('list'), next.userListCollapsed ? 'collapsed' : 'expanded');
  }
  if (prev.roomsSectionCollapsed !== next.roomsSectionCollapsed) {
    writeStorage(storageKey('rooms'), next.roomsSectionCollapsed ? 'collapsed' : 'expanded');
  }
  if (prev.menuSectionCollapsed !== next.menuSectionCollapsed) {
    userChoseMenu = true;
    writeStorage(storageKey('menu'), next.menuSectionCollapsed ? 'collapsed' : 'expanded');
  }
}

export function getSidebarState(): SidebarState {
  return state;
}

export function getDerivedSidebar(): DerivedSidebar {
  return snapshot.derived;
}

export function getSidebarSnapshot(): SidebarSnapshot {
  return snapshot;
}

export function subscribeSidebar(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function dispatchSidebar(action: SidebarAction) {
  const next = sidebarReducer(state, action);
  if (next === state) return;
  const prev = state;
  state = next;
  snapshot = {state: next, derived: deriveSidebar(next)};
  persistDiff(prev, next, action);
  projectSidebarToDom(next);
  listeners.forEach(listener => listener());
}

const SERVER_SNAPSHOT: SidebarSnapshot = {
  state: createInitialSidebarState(),
  derived: deriveSidebar(createInitialSidebarState()),
};

export function useSidebar(): SidebarSnapshot {
  return useSyncExternalStore(subscribeSidebar, getSidebarSnapshot, () => SERVER_SNAPSHOT);
}

export function useSidebarView(): RailView {
  return useSyncExternalStore(subscribeSidebar, () => state.view, () => 'bots');
}

export function useSidebarFolded(): boolean {
  return useSyncExternalStore(subscribeSidebar, () => snapshot.derived.folded, () => false);
}

export function useSidebarPeeking(): boolean {
  return useSyncExternalStore(subscribeSidebar, () => snapshot.derived.panelMode === 'peeking', () => false);
}

export function useSidebarSection(section: RailSection): boolean {
  return useSyncExternalStore(
    subscribeSidebar,
    () => section === 'rooms' ? state.roomsSectionCollapsed : section === 'list' ? snapshot.derived.folded : state.menuSectionCollapsed,
    () => false,
  );
}

// Install global DOM listeners once in real browser environments (unit harnesses run with no DOM).
if (typeof document !== 'undefined' && document.documentElement && typeof document.addEventListener === 'function'
    && typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  projectSidebarToDom(state);
  document.addEventListener('click', event => {
    const section = (event.target as Element | null)?.closest<HTMLElement>('[data-rail-toggle]')?.dataset.railToggle;
    if (section === 'list') dispatchSidebar({type: 'TOGGLE_LIST_FOLD'});
    else if (section === 'rooms' || section === 'menu') dispatchSidebar({type: 'TOGGLE_SECTION', section});
  });
  // Ctrl+\ (Cmd+\ on a Mac) hides or shows the list; Esc, a choice in the list or a click outside closes peeking.
  document.addEventListener('keydown', event => {
    if (event.key === '\\' && (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey) {
      event.preventDefault();
      dispatchSidebar({type: 'TOGGLE_LIST_FOLD'});
    } else if (event.key === 'Escape' && snapshot.derived.panelMode === 'peeking') {
      event.preventDefault();
      dispatchSidebar({type: 'SET_PEEKING', open: false});
    }
  });
  document.addEventListener('click', event => {
    if (snapshot.derived.panelMode !== 'peeking') return;
    const target = event.target as Element | null;
    const rail = target?.closest('#navigation-rail');
    // A file opened from the Files tree keeps the tree open so the next file is one click away.
    const choice = target?.closest('.bot-item, [role="treeitem"]:not([aria-expanded])');
    if (!rail || (choice && !choice.closest('#rail-files'))) {
      dispatchSidebar({type: 'SET_PEEKING', open: false});
    }
  });
  window.addEventListener('resize', () => {
    if (userChoseMenu) return;
    dispatchSidebar({type: 'SET_MENU_DEFAULT', collapsed: window.innerHeight < SHORT_WINDOW});
  });
}
