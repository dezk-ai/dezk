import {expect, test} from '@playwright/test';
import {
  createInitialRightSidebarState,
  deriveRightSidebar,
  isRightSidebarOverlay,
  rightSidebarReducer,
  type RightSidebarContext,
} from '../src/right-sidebar/model';

const ctx = (overrides: Partial<RightSidebarContext> = {}): RightSidebarContext => ({
  simple: false,
  phone: false,
  desktopInPane: false,
  roomOpen: false,
  extensionAssistantOpen: false,
  alertsAvailable: true,
  ...overrides,
});

test('isRightSidebarOverlay recognizes only alerts and connectors', () => {
  expect(isRightSidebarOverlay('alerts')).toBe(true);
  expect(isRightSidebarOverlay('connectors')).toBe(true);
  expect(isRightSidebarOverlay('settings')).toBe(false);
  expect(isRightSidebarOverlay('account')).toBe(false);
  expect(isRightSidebarOverlay(null)).toBe(false);
});

test('alerts and connectors enforce strict XOR across open and toggle transitions', () => {
  let s = createInitialRightSidebarState({context: ctx()});
  expect(deriveRightSidebar(s)).toMatchObject({
    activeOverlay: null,
    alertsOpen: false,
    connectorsOpen: false,
    anyOverlayOpen: false,
    panelClass: '',
    dockVisible: true,
    activeSurface: 'computer',
  });

  // Open alerts -> connectors closed, docked panel hidden.
  s = rightSidebarReducer(s, {type: 'OPEN_OVERLAY', overlay: 'alerts'});
  expect(deriveRightSidebar(s)).toMatchObject({
    activeOverlay: 'alerts',
    alertsOpen: true,
    connectorsOpen: false,
    anyOverlayOpen: true,
    panelClass: 'panel-hidden',
    dockVisible: false,
    activeSurface: 'alerts',
  });

  // Open connectors directly -> alerts immediately closes (XOR).
  s = rightSidebarReducer(s, {type: 'OPEN_OVERLAY', overlay: 'connectors'});
  expect(deriveRightSidebar(s)).toMatchObject({
    activeOverlay: 'connectors',
    alertsOpen: false,
    connectorsOpen: true,
    anyOverlayOpen: true,
    panelClass: 'panel-hidden',
    dockVisible: false,
    activeSurface: 'connectors',
  });

  // Toggle alerts while connectors is open -> switches cleanly to alerts.
  s = rightSidebarReducer(s, {type: 'TOGGLE_OVERLAY', overlay: 'alerts'});
  expect(deriveRightSidebar(s)).toMatchObject({
    activeOverlay: 'alerts',
    alertsOpen: true,
    connectorsOpen: false,
    panelClass: 'panel-hidden',
    activeSurface: 'alerts',
  });

  // Toggle alerts again -> closes overlay and restores auto docked desktop.
  s = rightSidebarReducer(s, {type: 'TOGGLE_OVERLAY', overlay: 'alerts'});
  expect(deriveRightSidebar(s)).toMatchObject({
    activeOverlay: null,
    alertsOpen: false,
    connectorsOpen: false,
    anyOverlayOpen: false,
    panelClass: '',
    dockVisible: true,
    activeSurface: 'computer',
  });
});

test('overlays and docked panel enforce strict XOR and preserve explicit closed preference', () => {
  // Explicit open -> opening overlay clears screenExpanded and closes Simple dock without changing Full dockPreference.
  let s = createInitialRightSidebarState({
    context: ctx({simple: true}),
    dockPreference: 'auto',
    simpleDockOpen: true,
    screenExpanded: true,
  });
  expect(deriveRightSidebar(s)).toMatchObject({panelClass: 'panel-shown', dockVisible: true, activeSurface: 'computer'});

  s = rightSidebarReducer(s, {type: 'OPEN_OVERLAY', overlay: 'connectors'});
  expect(s.screenExpanded).toBe(false);
  expect(s.simpleDockOpen).toBe(false);
  expect(s.dockPreference).toBe('auto');
  expect(deriveRightSidebar(s)).toMatchObject({panelClass: 'panel-hidden', dockVisible: false, activeSurface: 'connectors'});

  // Closing overlay in Simple mode keeps docked panel hidden (does not pop Computer back up).
  s = rightSidebarReducer(s, {type: 'CLOSE_OVERLAY'});
  expect(deriveRightSidebar(s)).toMatchObject({panelClass: 'panel-hidden', dockVisible: false, activeSurface: null});

  // Hiding the dock in Simple mode leaves Full mode dockPreference untouched.
  s = rightSidebarReducer(s, {type: 'OPEN_COMPUTER'});
  expect(s.simpleDockOpen).toBe(true);
  expect(deriveRightSidebar(s)).toMatchObject({panelClass: 'panel-shown', dockVisible: true, activeSurface: 'computer'});
  s = rightSidebarReducer(s, {type: 'HIDE_DOCK'});
  expect(s.simpleDockOpen).toBe(false);
  expect(s.dockPreference).toBe('auto');
  s = rightSidebarReducer(s, {type: 'SYNC_CONTEXT', context: ctx({simple: false})});
  expect(deriveRightSidebar(s)).toMatchObject({panelClass: '', dockVisible: true, activeSurface: 'computer'});

  // Explicit closed -> opening and closing overlay preserves closed preference on desktop.
  let c = createInitialRightSidebarState({context: ctx(), dockPreference: 'closed'});
  c = rightSidebarReducer(c, {type: 'OPEN_OVERLAY', overlay: 'alerts'});
  expect(c.dockPreference).toBe('closed');
  c = rightSidebarReducer(c, {type: 'CLOSE_OVERLAY'});
  expect(deriveRightSidebar(c)).toMatchObject({panelClass: 'panel-hidden', dockVisible: false, activeSurface: null});

  // OPEN_COMPUTER and SHOW_DOCK close any active overlay.
  c = rightSidebarReducer(c, {type: 'OPEN_OVERLAY', overlay: 'connectors'});
  c = rightSidebarReducer(c, {type: 'OPEN_COMPUTER', pulse: true});
  expect(c.overlay).toBeNull();
  expect(c.computerPulse).toBe(1);
  expect(deriveRightSidebar(c)).toMatchObject({panelClass: 'panel-shown', dockVisible: true, activeSurface: 'computer'});

  c = rightSidebarReducer(c, {type: 'OPEN_OVERLAY', overlay: 'alerts'});
  c = rightSidebarReducer(c, {type: 'SHOW_DOCK'});
  expect(c.overlay).toBeNull();
  expect(deriveRightSidebar(c)).toMatchObject({panelClass: 'panel-shown', dockVisible: true, activeSurface: 'computer'});
});

test('alertsAvailable gates opening alerts and closes alerts when revoked via SYNC_CONTEXT', () => {
  let s = createInitialRightSidebarState({overlay: 'alerts', context: ctx({alertsAvailable: false})});
  expect(s.overlay).toBeNull();

  s = rightSidebarReducer(s, {type: 'OPEN_OVERLAY', overlay: 'alerts'});
  expect(s.overlay).toBeNull();

  s = rightSidebarReducer(s, {type: 'SYNC_CONTEXT', context: ctx({alertsAvailable: true})});
  s = rightSidebarReducer(s, {type: 'OPEN_OVERLAY', overlay: 'alerts'});
  expect(s.overlay).toBe('alerts');

  s = rightSidebarReducer(s, {type: 'SYNC_CONTEXT', context: ctx({alertsAvailable: false})});
  expect(s.overlay).toBeNull();
});

test('entering desktopInPane resets transient open dockPreference to auto', () => {
  let s = createInitialRightSidebarState({context: ctx(), dockPreference: 'open'});
  s = rightSidebarReducer(s, {type: 'SYNC_CONTEXT', context: ctx({desktopInPane: true})});
  expect(s.dockPreference).toBe('auto');
  expect(deriveRightSidebar(s)).toMatchObject({panelClass: '', dockVisible: false});

  // OPEN_COMPUTER with pulse while desktop is in pane pulses without forcing dock open.
  s = rightSidebarReducer(s, {type: 'OPEN_OVERLAY', overlay: 'connectors'});
  s = rightSidebarReducer(s, {type: 'OPEN_COMPUTER', pulse: true});
  expect(s.overlay).toBeNull();
  expect(s.dockPreference).toBe('auto');
  expect(s.computerPulse).toBe(1);

  // OPEN_COMPUTER without pulse opens dock even when desktop is in pane.
  s = rightSidebarReducer(s, {type: 'OPEN_COMPUTER', pulse: false});
  expect(s.dockPreference).toBe('open');

  // sidePanelVisible honors narrowPanel, splitApp (when not roomOpen), and popout.
  expect(deriveRightSidebar(createInitialRightSidebarState({context: ctx({narrowPanel: true})})).sidePanelVisible).toBe(false);
  expect(deriveRightSidebar(createInitialRightSidebarState({context: ctx({narrowPanel: true}), dockPreference: 'open'})).sidePanelVisible).toBe(true);
  expect(deriveRightSidebar(createInitialRightSidebarState({context: ctx({splitApp: true})})).sidePanelVisible).toBe(false);
  expect(deriveRightSidebar(createInitialRightSidebarState({context: ctx({splitApp: true, roomOpen: true})})).sidePanelVisible).toBe(true);
  expect(deriveRightSidebar(createInitialRightSidebarState({context: ctx({popout: true})})).sidePanelVisible).toBe(false);
});

test('ASSISTANT_PANEL_EVENT manages openAssistants, assistantView reset, show XOR, and phone hide', () => {
  let s = createInitialRightSidebarState({context: ctx({phone: true})});
  s = rightSidebarReducer(s, {type: 'OPEN_OVERLAY', overlay: 'alerts'});
  s = rightSidebarReducer(s, {
    type: 'ASSISTANT_PANEL_EVENT',
    detail: {assistant: 'admin', open: true, view: 'skills', show: true},
  });
  expect(s.openAssistants).toEqual(['admin']);
  expect(s.assistantView).toBe('skills');
  expect(s.overlay).toBeNull();
  expect(deriveRightSidebar(s)).toMatchObject({dockKind: 'assistant', panelClass: 'panel-shown', dockVisible: true});

  s = rightSidebarReducer(s, {type: 'ASSISTANT_PANEL_EVENT', detail: {hide: true}});
  expect(s.dockPreference).toBe('closed');
  expect(deriveRightSidebar(s)).toMatchObject({panelClass: 'panel-hidden', dockVisible: false});

  // Closing the last assistant resets assistantView back to about.
  s = rightSidebarReducer(s, {type: 'ASSISTANT_PANEL_EVENT', detail: {assistant: 'admin', open: false}});
  expect(s.openAssistants).toEqual([]);
  expect(s.assistantView).toBe('about');
  expect(deriveRightSidebar(s).dockKind).toBe('computer');
});
