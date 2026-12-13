/* Collapsible sidebar sections: the rooms list and the lower menu.
 * Both clients (the standalone application and the template page) load this
 * bundle, so the rooms state lives on <html> as data-rail-rooms and home.css keys on it.
 * The menu state has no attribute there: app.tsx turns it into data-icon-menu on #rail-menu
 * only where the icon menu can show its names. Any button with data-rail-toggle="<section>" toggles it;
 * React toggles read the state with useRailSection for their aria-expanded.
 * Each viewer's choice is remembered in localStorage when storage is usable. */
import {useSyncExternalStore} from 'react';

/* Owner, 2026-11-07: 'list' hides the rail's list, so only the icon strip stays; html carries
 * it as data-rail-list, and the stylesheet applies it only where a fine pointer can hover for names. */
export type RailSection = 'rooms' | 'menu' | 'list';
const SECTIONS: RailSection[] = ['rooms', 'menu', 'list'];
const ROOMS_ATTRIBUTE = 'railRooms';
// The menu state last announced, so a resize that changes the unchosen default updates the toggles.
let menuCollapsed: boolean | null = null;
// Below this height the menu starts compact unless the viewer chose otherwise,
// so the bot list keeps a usable number of rows.
export const SHORT_WINDOW = 760;
const listeners = new Set<() => void>();
// This page's choices; they also cover a private window where storage fails.
const chosen = new Map<RailSection, boolean>();
const key = (section: RailSection) => `ap.rail.${section}`;

function stored(section: RailSection): boolean | null {
  let value: string | null = null;
  try { value = localStorage.getItem(key(section)); } catch (_) { /* storage is optional */ }
  return value === 'collapsed' ? true : value === 'expanded' ? false : null;
}

/* The list control hides or shows the list; while a list is open over the content, it closes that list. */
export const railToggleTip = (section: RailSection, collapsed: boolean, flyout = false) =>
  section === 'rooms' ? (collapsed ? 'Show rooms' : 'Hide rooms')
    : section === 'list' ? (flyout ? 'Close (Esc)' : collapsed ? 'Show the list (Ctrl+\\)' : 'Hide the list (Ctrl+\\)')
      : (collapsed ? 'Make the menu larger' : 'Make the menu smaller');

export function railCollapsed(section: RailSection): boolean {
  const choice = chosen.get(section) ?? stored(section);
  if (choice !== null) return choice;
  return section === 'menu' && window.innerHeight < SHORT_WINDOW;
}

function apply() {
  const root = document.documentElement;
  const rooms = railCollapsed('rooms');
  if (rooms) root.dataset[ROOMS_ATTRIBUTE] = 'collapsed'; else delete root.dataset[ROOMS_ATTRIBUTE];
  menuCollapsed = railCollapsed('menu');
  const list = railCollapsed('list');
  if (list) root.dataset.railList = 'collapsed'; else delete root.dataset.railList;
  if (splitFold) root.dataset.railSplit = 'fold'; else delete root.dataset.railSplit;
  if (!list && !splitFold) delete root.dataset.railFlyout;
  for (const section of SECTIONS) {
    const collapsed = section === 'rooms' ? rooms : section === 'list' ? list || splitFold : menuCollapsed;
    for (const button of document.querySelectorAll<HTMLElement>(`[data-rail-toggle="${section}"]`)) {
      button.setAttribute('aria-expanded', String(!collapsed));
      button.dataset.railTooltip = railToggleTip(section, collapsed, section === 'list' && railFlyout());
    }
  }
  listeners.forEach(listener => listener());
}

/* The owner (2026-11-07): beside split panes the strip stays, whatever the list choice, and the list
 * opens over the panes. app.tsx sets this from the layout; html carries it as data-rail-split. */
let splitFold = false;
export const railFolded = () => railCollapsed('list') || splitFold;
export function setRailSplit(on: boolean) {
  if (on === splitFold) return;
  splitFold = on;
  apply();
}
export function useRailFolded(): boolean {
  return useSyncExternalStore(listener => { listeners.add(listener); return () => listeners.delete(listener); },
    railFolded, () => false);
}

export function setRailCollapsed(section: RailSection, collapsed: boolean) {
  chosen.set(section, collapsed);
  try { localStorage.setItem(key(section), collapsed ? 'collapsed' : 'expanded'); } catch (_) { /* this page only */ }
  apply();
}

/* Collapses the expanded rail list or closes the open rail flyout — the same action as the strip's list toggle. */
export function closeRailList() {
  if (railFlyout() || splitFold) setRailFlyout(false);
  else setRailCollapsed('list', true);
}

/* ADR 0178 (product owner design E, 2026-10-19): the strip at the left of the rail shows the
 * bots, the rooms or the Files tree. The viewer's choice is remembered like the sections. */
export type RailView = 'bots' | 'rooms' | 'files';
const VIEWS: RailView[] = ['bots', 'rooms', 'files'];
let view: RailView | null = null;
const viewListeners = new Set<() => void>();
function currentView(): RailView {
  if (view) return view;
  let value: string | null = null;
  try { value = localStorage.getItem('ap.rail.view'); } catch (_) { /* storage is optional */ }
  return view = VIEWS.includes(value as RailView) ? value as RailView : 'bots';
}
/* With the list hidden, a view switch opens the list over the content (the flyout) until a
 * choice, Esc or a click outside closes it. */
export const railFlyout = () => document.documentElement.dataset.railFlyout === 'open';
export function setRailFlyout(open: boolean) {
  const root = document.documentElement;
  if (open && railFolded()) root.dataset.railFlyout = 'open'; else delete root.dataset.railFlyout;
  listeners.forEach(listener => listener());
}
export function useRailFlyout(): boolean {
  return useSyncExternalStore(listener => { listeners.add(listener); return () => listeners.delete(listener); },
    railFlyout, () => false);
}

export function setRailView(next: RailView) {
  if (next === currentView()) return;
  view = next;
  try { localStorage.setItem('ap.rail.view', next); } catch (_) { /* this page only */ }
  viewListeners.forEach(listener => listener());
}
export function useRailView(): RailView {
  return useSyncExternalStore(listener => { viewListeners.add(listener); return () => viewListeners.delete(listener); },
    currentView, () => 'bots');
}

export function useRailSection(section: RailSection): boolean {
  return useSyncExternalStore(listener => { listeners.add(listener); return () => listeners.delete(listener); },
    () => railCollapsed(section), () => false);
}

// Only a real page: unit harnesses run this bundle with a stub document.
if (typeof document !== 'undefined' && document.documentElement && typeof document.addEventListener === 'function'
    && typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  apply();
  document.addEventListener('click', event => {
    const section = (event.target as Element | null)?.closest<HTMLElement>('[data-rail-toggle]')?.dataset.railToggle;
    // Owner, 2026-11-07: one toggle, no pin; while a list is open over the content, the control closes it.
    if (section === 'list' && (railFlyout() || splitFold)) setRailFlyout(!railFlyout());
    else if (section === 'rooms' || section === 'menu' || section === 'list') setRailCollapsed(section, !railCollapsed(section));
  });
  // Ctrl+\ (Cmd+\ on a Mac) hides or shows the list; Esc, a choice in the list or a click
  // outside the rail closes the flyout.
  document.addEventListener('keydown', event => {
    if (event.key === '\\' && (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey) {
      event.preventDefault();
      if (splitFold) setRailFlyout(!railFlyout()); else setRailCollapsed('list', !railCollapsed('list'));
    } else if (event.key === 'Escape' && railFlyout()) setRailFlyout(false);
  });
  document.addEventListener('click', event => {
    if (!railFlyout()) return;
    const target = event.target as Element | null;
    const rail = target?.closest('#navigation-rail');
    // The owner (2026-11-11): a file opened from the Files tree keeps the tree open, so the next file is one click away.
    const choice = target?.closest('.bot-item, [role="treeitem"]:not([aria-expanded])');
    if (!rail || choice && !choice.closest('#rail-files')) setRailFlyout(false);
  });
  // Only the unchosen menu default depends on the window height.
  window.addEventListener('resize', () => { if (railCollapsed('menu') !== menuCollapsed) apply(); });
}
