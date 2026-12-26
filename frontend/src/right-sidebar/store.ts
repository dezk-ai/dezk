/* Centralized right-sidebar store: single state instance, panel width persistence, and overlay focus management. */
import {useSyncExternalStore} from 'react';
import {
  createInitialRightSidebarState,
  deriveRightSidebar,
  rightSidebarReducer,
  type DerivedRightSidebar,
  type RightSidebarAction,
  type RightSidebarOverlay,
  type RightSidebarState,
} from './model';

export const PANEL_MIN = 260;
export const PANEL_MAX = 760;
export const PANEL_STEP = 32;
export const PANEL_STORAGE_KEY = 'dezk.panelWidth';

export type RightSidebarSnapshot = {
  readonly state: RightSidebarState;
  readonly derived: DerivedRightSidebar;
};

export function readSavedPanelWidth(): number | null {
  if (typeof localStorage === 'undefined') return null;
  try {
    const raw = Number(localStorage.getItem(PANEL_STORAGE_KEY));
    return Number.isFinite(raw) && raw >= PANEL_MIN && raw <= PANEL_MAX ? raw : null;
  } catch {
    return null;
  }
}

export function savePanelWidth(width: number | null) {
  if (typeof localStorage === 'undefined') return;
  try {
    if (width === null) localStorage.removeItem(PANEL_STORAGE_KEY);
    else localStorage.setItem(PANEL_STORAGE_KEY, String(Math.round(width)));
  } catch {
    /* storage unavailable */
  }
}

let state: RightSidebarState = createInitialRightSidebarState({panelWidth: readSavedPanelWidth()});
let snapshot: RightSidebarSnapshot = {state, derived: deriveRightSidebar(state)};
const listeners = new Set<() => void>();

let overlayOpener: Element | null = null;
let overlayOpenedByKeyboard = false;

const SERVER_SNAPSHOT: RightSidebarSnapshot = {
  state: createInitialRightSidebarState(),
  derived: deriveRightSidebar(createInitialRightSidebarState()),
};

function notify() {
  listeners.forEach(listener => listener());
}

export function initRightSidebarStore(overrides: Partial<RightSidebarState> = {}, {notify: shouldNotify = true}: {notify?: boolean} = {}) {
  overlayOpener = null;
  overlayOpenedByKeyboard = false;
  state = createInitialRightSidebarState({
    panelWidth: readSavedPanelWidth(),
    ...overrides,
  });
  snapshot = {state, derived: deriveRightSidebar(state)};
  if (shouldNotify) notify();
}

export function getRightSidebarState(): RightSidebarState {
  return state;
}

export function getRightSidebarSnapshot(): RightSidebarSnapshot {
  return snapshot;
}

export function subscribeRightSidebar(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function dispatchRightSidebar(action: RightSidebarAction) {
  const next = rightSidebarReducer(state, action);
  if (next === state) return;
  state = next;
  snapshot = {state: next, derived: deriveRightSidebar(next)};
  notify();
}

export function useRightSidebar(): RightSidebarSnapshot {
  return useSyncExternalStore(subscribeRightSidebar, getRightSidebarSnapshot, () => SERVER_SNAPSHOT);
}

export function useRightSidebarOverlay(): RightSidebarOverlay | null {
  return useSyncExternalStore(subscribeRightSidebar, () => state.overlay, () => null);
}

const OVERLAY_BUTTON_FALLBACKS: Record<RightSidebarOverlay, readonly string[]> = {
  alerts: ['#alerts-button', '#open-navigation'],
  connectors: ['#plugins-button', '#open-navigation'],
};

function insideRightOverlay(el: Element | null): boolean {
  return Boolean(el && (el.closest('#alerts') || el.closest('#connectors')));
}

function captureOverlayOpener(overlay: RightSidebarOverlay, preferred?: Element | null) {
  if (typeof document === 'undefined') return;
  if (preferred && preferred !== document.body && preferred.isConnected && !insideRightOverlay(preferred)) {
    overlayOpener = preferred;
    overlayOpenedByKeyboard = Boolean(preferred instanceof HTMLElement && preferred.matches(':focus-visible'));
    return;
  }
  const active = document.activeElement;
  if (active && active !== document.body && active.isConnected && !insideRightOverlay(active)) {
    overlayOpener = active;
    overlayOpenedByKeyboard = Boolean(active instanceof HTMLElement && active.matches(':focus-visible'));
    return;
  }
  const fallback = document.querySelector<HTMLElement>(OVERLAY_BUTTON_FALLBACKS[overlay][0]);
  if (fallback && !insideRightOverlay(fallback)) {
    overlayOpener = fallback;
    overlayOpenedByKeyboard = false;
  }
}

export function consumeOverlayOpenedByKeyboard(): boolean {
  const value = overlayOpenedByKeyboard;
  overlayOpenedByKeyboard = false;
  return value;
}

export function openRightSidebarOverlay(overlay: RightSidebarOverlay, opener?: Element | null) {
  if (overlay === 'alerts' && !state.context.alertsAvailable) return;
  captureOverlayOpener(overlay, opener);
  dispatchRightSidebar({type: 'OPEN_OVERLAY', overlay});
}

export function toggleRightSidebarOverlay(overlay: RightSidebarOverlay, opener?: Element | null) {
  if (state.overlay === overlay) {
    closeRightSidebarOverlay(true);
    return;
  }
  openRightSidebarOverlay(overlay, opener);
}

export function closeRightSidebarOverlay(restoreFocus = false) {
  const closing = state.overlay;
  const prevOpener = overlayOpener;
  overlayOpener = null;
  overlayOpenedByKeyboard = false;
  if (closing === null) return;
  dispatchRightSidebar({type: 'CLOSE_OVERLAY'});
  if (!restoreFocus || typeof document === 'undefined') return;

  const restoreTarget = (el: HTMLElement) => {
    el.dataset.quietTooltip = '';
    try { el.focus({preventScroll: true}); }
    finally { delete el.dataset.quietTooltip; }
    return document.activeElement === el;
  };
  if (prevOpener instanceof HTMLElement && prevOpener !== document.body && prevOpener.isConnected
      && !prevOpener.closest('[hidden]') && prevOpener.getClientRects().length > 0) {
    if (restoreTarget(prevOpener)) return;
  }
  for (const selector of OVERLAY_BUTTON_FALLBACKS[closing]) {
    const el = document.querySelector<HTMLElement>(selector);
    if (!el || el.closest('[hidden]')) continue;
    if (restoreTarget(el)) return;
  }
}
