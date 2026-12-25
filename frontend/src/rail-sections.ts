/* Compatibility facade backed solely by ./sidebar/model and ./sidebar/store. */
export {railToggleTip, SHORT_WINDOW, type RailSection} from './sidebar/model';
export type RailView = 'bots' | 'rooms' | 'files';
import type {RailSection} from './sidebar/model';
import {
  dispatchSidebar,
  getDerivedSidebar,
  getSidebarState,
  useSidebarFolded,
  useSidebarPeeking,
  useSidebarSection,
  useSidebarView,
} from './sidebar/store';

export function railCollapsed(section: RailSection): boolean {
  const s = getSidebarState();
  return section === 'rooms' ? s.roomsSectionCollapsed : section === 'list' ? getDerivedSidebar().folded : s.menuSectionCollapsed;
}

export const railFolded = () => getDerivedSidebar().folded;
export const railFlyout = () => getDerivedSidebar().panelMode === 'peeking';

export function setRailSplit(on: boolean) {
  const ctx = getSidebarState().context;
  if (ctx.splitPanes === on) return;
  dispatchSidebar({type: 'SYNC_CONTEXT', context: {...ctx, splitPanes: on}});
}

export function setRailCollapsed(section: RailSection, collapsed: boolean) {
  if (section === 'list') dispatchSidebar({type: 'SET_LIST_COLLAPSED', collapsed});
  else dispatchSidebar({type: 'SET_SECTION_COLLAPSED', section, collapsed});
}

export function closeRailList() {
  dispatchSidebar({type: 'CLOSE_PANEL'});
}

export function setRailFlyout(open: boolean) {
  dispatchSidebar({type: 'SET_PEEKING', open});
}

export function setRailView(next: RailView) {
  dispatchSidebar({type: 'SELECT_VIEW', view: next});
}

export const useRailFolded = useSidebarFolded;
export const useRailFlyout = useSidebarPeeking;
export const useRailView = useSidebarView;
export const useRailSection = useSidebarSection;
