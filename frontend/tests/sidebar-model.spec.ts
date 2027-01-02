import {expect, test} from '@playwright/test';
import {
  classifyDrawer,
  createInitialSidebarState,
  deriveSidebar,
  resolveBackTarget,
  resolveSidebarDestinations,
  resolveSidebarPanelItems,
  sidebarReducer,
  type SidebarFoldContext,
} from '../src/sidebar/model';
import type {Bootstrap} from '../src/app-types';

const ctx = (overrides: Partial<SidebarFoldContext> = {}): SidebarFoldContext => ({
  splitPanes: false,
  embeddedPage: false,
  activeDestination: false,
  phone: false,
  ...overrides,
});

test('classifyDrawer categorizes embedded pages, overlay drawers, and modals explicitly', () => {
  expect(classifyDrawer(null, [])).toBeNull();
  expect(classifyDrawer('settings', [])).toBe('embedded-page');
  expect(classifyDrawer('activity', [])).toBe('embedded-page');
  expect(classifyDrawer('apps', [])).toBe('embedded-page');
  expect(classifyDrawer('library', [])).toBe('embedded-page');
  expect(classifyDrawer('routines', [])).toBe('embedded-page');
  expect(classifyDrawer('custom-page' as any, ['custom-page'])).toBe('embedded-page');
  expect(classifyDrawer('connectors', [])).toBe('overlay-drawer');
  expect(classifyDrawer('alerts', [])).toBe('overlay-drawer');
  expect(classifyDrawer('account', [])).toBe('modal');
  expect(classifyDrawer('agent-settings', [])).toBe('modal');
  expect(classifyDrawer('chat-bots', [])).toBe('modal');
});

test('embedded page folds sidebar without mutating userListCollapsed and restores prior state on close', () => {
  // Prior expanded -> opens embedded -> folds (peeking false) -> peeks -> closes -> restores expanded (peeking false).
  let s = createInitialSidebarState({view: 'bots', userListCollapsed: false});
  expect(deriveSidebar(s)).toMatchObject({contextFolded: false, folded: false, panelMode: 'expanded', panelVisible: true, suppressListSelection: false});

  s = sidebarReducer(s, {type: 'SYNC_CONTEXT', context: ctx({embeddedPage: true, activeDestination: true})});
  expect(s.userListCollapsed).toBe(false);
  expect(deriveSidebar(s)).toMatchObject({contextFolded: true, folded: true, panelMode: 'collapsed', panelVisible: false, resizesEmbeddedPage: false, suppressListSelection: true});

  s = sidebarReducer(s, {type: 'TOGGLE_STRIP_VIEW', view: 'rooms'});
  expect(s.view).toBe('rooms');
  expect(deriveSidebar(s)).toMatchObject({panelMode: 'peeking', panelVisible: true, resizesEmbeddedPage: true, suppressListSelection: true});

  // Closing embedded page clears peeking and restores expanded rail cleanly.
  s = sidebarReducer(s, {type: 'SYNC_CONTEXT', context: ctx()});
  expect(s.userListCollapsed).toBe(false);
  expect(s.peeking).toBe(false);
  expect(deriveSidebar(s)).toMatchObject({contextFolded: false, folded: false, panelMode: 'expanded', resizesEmbeddedPage: false, suppressListSelection: false});

  // Prior manually collapsed -> opens embedded -> closes -> stays collapsed.
  let c = createInitialSidebarState({userListCollapsed: true});
  c = sidebarReducer(c, {type: 'SYNC_CONTEXT', context: ctx({embeddedPage: true, activeDestination: true})});
  c = sidebarReducer(c, {type: 'SYNC_CONTEXT', context: ctx()});
  expect(c.userListCollapsed).toBe(true);
  expect(deriveSidebar(c)).toMatchObject({contextFolded: false, folded: true, panelMode: 'collapsed'});
});

test('overlay drawer suppresses list selection without folding, and modals leave sidebar untouched', () => {
  const base = createInitialSidebarState({view: 'bots', userListCollapsed: false});
  const overlay = sidebarReducer(base, {type: 'SYNC_CONTEXT', context: ctx({activeDestination: true})});
  expect(deriveSidebar(overlay)).toMatchObject({contextFolded: false, folded: false, panelMode: 'expanded', suppressListSelection: true});

  const modal = sidebarReducer(base, {type: 'SYNC_CONTEXT', context: ctx()});
  expect(modal).toBe(base);
});

test('all three strip views obey identical TOGGLE_STRIP_VIEW transitions', () => {
  for (const view of ['bots', 'rooms', 'files'] as const) {
    const other = view === 'bots' ? 'rooms' : 'bots';
    // Expanded + click active -> collapses userListCollapsed.
    let s = createInitialSidebarState({view, userListCollapsed: false});
    s = sidebarReducer(s, {type: 'TOGGLE_STRIP_VIEW', view});
    expect(s.userListCollapsed, `${view} expanded->collapsed`).toBe(true);
    expect(deriveSidebar(s).panelMode).toBe('collapsed');

    // Collapsed + click same -> expands.
    s = sidebarReducer(s, {type: 'TOGGLE_STRIP_VIEW', view});
    expect(s.userListCollapsed, `${view} collapsed->expanded`).toBe(false);
    expect(deriveSidebar(s).panelMode).toBe('expanded');

    // Context-folded (embedded page) + click view -> peeking; click other -> stays peeking; click active -> collapsed.
    s = sidebarReducer(s, {type: 'SYNC_CONTEXT', context: ctx({embeddedPage: true, activeDestination: true})});
    s = sidebarReducer(s, {type: 'TOGGLE_STRIP_VIEW', view});
    expect(deriveSidebar(s)).toMatchObject({panelMode: 'peeking', resizesEmbeddedPage: true});
    s = sidebarReducer(s, {type: 'TOGGLE_STRIP_VIEW', view: other});
    expect(s.view).toBe(other);
    expect(deriveSidebar(s)).toMatchObject({panelMode: 'peeking', resizesEmbeddedPage: true});
    s = sidebarReducer(s, {type: 'TOGGLE_STRIP_VIEW', view: other});
    expect(deriveSidebar(s)).toMatchObject({panelMode: 'collapsed', resizesEmbeddedPage: false});
  }
});

test('peeking invariant never remains true when unfolded', () => {
  let s = createInitialSidebarState({userListCollapsed: false, peeking: true});
  expect(s.peeking).toBe(false);
  s = sidebarReducer(s, {type: 'SET_PEEKING', open: true});
  expect(s.peeking).toBe(false);
  s = sidebarReducer(s, {type: 'SYNC_CONTEXT', context: ctx({splitPanes: true})});
  s = sidebarReducer(s, {type: 'SET_PEEKING', open: true});
  expect(s.peeking).toBe(true);
  s = sidebarReducer(s, {type: 'SYNC_CONTEXT', context: ctx({splitPanes: false})});
  expect(s.peeking).toBe(false);
});

test('resolveSidebarPanelItems and resolveBackTarget compute uniform panel states', () => {
  const activeDestItems = resolveSidebarPanelItems({
    rooms: true, files: true, menuFolds: true,
    activeView: 'bots', panelVisible: false, activeDestination: true, mainWorkspaceView: null,
  });
  expect(activeDestItems.map(i => [i.id, i.pressed, i.current])).toEqual([
    ['bots', false, false],
    ['rooms', false, false],
    ['files', false, false],
  ]);

  const peekingFiles = resolveSidebarPanelItems({
    rooms: true, files: true, menuFolds: true,
    activeView: 'files', panelVisible: true, activeDestination: true, mainWorkspaceView: null,
  });
  expect(peekingFiles.map(i => [i.id, i.pressed, i.current])).toEqual([
    ['bots', false, false],
    ['rooms', false, false],
    ['files', true, false],
  ]);

  expect(resolveBackTarget({roomOpen: true, filesRail: false})).toEqual({label: 'Rooms', ariaLabel: 'Back to rooms'});
  expect(resolveBackTarget({roomOpen: false, filesRail: true})).toEqual({label: 'Files', ariaLabel: 'Back to files'});
  expect(resolveBackTarget({roomOpen: false, filesRail: false})).toEqual({label: 'Agents', ariaLabel: 'Back to agents'});
});

test('resolveSidebarDestinations produces one canonical ordered list with uniform active state', () => {
  const shell = {
    chat: true, alerts: true, activity: true, settings: true,
    company_tabs: ['overview', 'people', 'security'],
  } as unknown as Bootstrap['shell'];
  const member = {organization: 'Acme'} as unknown as Bootstrap['member'];
  const list = resolveSidebarDestinations({
    shell, member, simple: true, drawer: 'settings',
    peopleTabs: ['people'], peoplePage: false, activeRailTab: null,
    companyTabs: ['overview', 'people', 'security'], companyTab: 'overview',
    railTabs: [], drawers: [], alertUnread: 3,
  });
  expect(list.map(d => [d.id, d.group, d.presentation, d.active, d.inAdvancedMenu])).toEqual([
    ['alerts', 'work', 'overlay-drawer', false, false],
    ['connectors', 'work', 'overlay-drawer', false, false],
    ['library', 'work', 'embedded-page', false, false],
    ['routines', 'work', 'embedded-page', false, false],
    ['apps', 'company', 'embedded-page', false, true],
    ['activity', 'company', 'embedded-page', false, true],
    ['people', 'company', 'embedded-page', false, true],
    ['settings', 'company', 'embedded-page', true, false],
  ]);
  expect(list.find(d => d.id === 'alerts')?.unreadCount).toBe(3);
  expect(list.find(d => d.id === 'settings')?.setupBadge).toBe(true);

  const overAdmin = resolveSidebarDestinations({
    shell, member, simple: false, drawer: 'settings', rightOverlay: 'connectors',
    peopleTabs: ['people'], peoplePage: false, activeRailTab: null,
    companyTabs: ['overview', 'people', 'security'], companyTab: 'overview',
    railTabs: [], drawers: [], alertUnread: 1,
  });
  expect(overAdmin.filter(d => d.presentation === 'overlay-drawer').map(d => [d.id, d.active])).toEqual([
    ['alerts', false],
    ['connectors', true],
  ]);
  expect(overAdmin.find(d => d.id === 'settings')?.active).toBe(true);

  const alertsOverAdmin = resolveSidebarDestinations({
    shell, member, simple: false, drawer: 'settings', rightOverlay: 'alerts',
    peopleTabs: ['people'], peoplePage: false, activeRailTab: null,
    companyTabs: ['overview', 'people', 'security'], companyTab: 'overview',
    railTabs: [], drawers: [], alertUnread: 1,
  });
  expect(alertsOverAdmin.filter(d => d.presentation === 'overlay-drawer').map(d => [d.id, d.active])).toEqual([
    ['alerts', true],
    ['connectors', false],
  ]);
  expect(alertsOverAdmin.find(d => d.id === 'settings')?.active).toBe(true);
});
