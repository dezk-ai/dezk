/* Shell slot accessors, route/section mapping, and shared live DOM hooks for app.tsx. */
import {useEffect, useMemo, useState, useSyncExternalStore} from 'react';
import type {AccountPage, AccountPageEntry, ApprovalListData, Bootstrap, MovedSection, SettingsTabData, ShellDrawer, ShellRail} from '../app-types';
import {LOCKED_DESKTOP} from '../computers';
import {TABS, type Drawer, type Tab} from '../route';
import {slotText, useSlot, type SlotEntry} from '../slots';

export type Shell = Bootstrap['shell'];
export type Options = {bootstrap: string; loginUrl: string; csrf: string};
export type AgentSection = 'edit' | 'routines' | 'skills';
export const AGENT_SECTIONS: readonly AgentSection[] = ['edit', 'routines', 'skills'];
export const agentSectionOf = (section: string | null | undefined): AgentSection =>
  section && (AGENT_SECTIONS as readonly string[]).includes(section) ? (section as AgentSection) : 'edit';
export const isNonBotView = () =>
  ['room-open', 'assistant-open', 'extension-assistant-open'].some(name => document.body.classList.contains(name));
export const skillUpdatePhrase = (count: number) =>
  count > 0 ? `, ${count === 1 ? '1 skill has' : `${count} skills have`} an update` : '';
export type PanelState = '' | 'panel-hidden' | 'panel-shown';
export type ExtensionPage = {id: string; render: SlotEntry['render']} & Extract<AccountPageEntry, {name: string}>;
export type ResolvedDrawer = {id: Drawer} & ShellDrawer;
export type ResolvedRail = {id: string} & ShellRail;
export type ResolvedRailTab = {id: Tab} & NonNullable<SettingsTabData['rail']>;
export type ListedBots = {bots: {id: string; name: string; icon?: string | null; kind?: string}[]; current: string | null};

/** `account.help`: an entry with an order of 100 or more shows after About Dezk, the others before What's new. */
export const HELP_AFTER_ABOUT = 100;
export const PEOPLE_TABS: string[] = ['people', 'groups'];

export const drawersOf = (shell: Shell): ResolvedDrawer[] => useSlot('shell.drawer')
  .filter(entry => (entry.data as ShellDrawer).shown(shell))
  .map(entry => ({id: entry.id as Drawer, ...entry.data as ShellDrawer}));

export const railsOf = (shell: Shell): ResolvedRail[] => useSlot('shell.rail')
  .filter(entry => (entry.data as ShellRail).shown(shell))
  .map(entry => ({id: entry.id, ...entry.data as ShellRail}));

export const extensionPages = (): ExtensionPage[] => useSlot('account.page')
  .filter(entry => 'name' in (entry.data as AccountPageEntry))
  .map(entry => ({id: entry.id, ...entry.data as Extract<AccountPageEntry, {name: string}>, render: entry.render}));

/** The extension's Account page that an old drawer name of a link opens, or none. */
export const pageOfOldDrawer = (name: Drawer | null) => name ? extensionPages().find(page => page.drawers?.includes(name)) ?? null : null;

/** The Admin tabs of an extension that are Company pages with their own rail button (SettingsTabData). */
export const railTabsOf = (tabs: Tab[]): ResolvedRailTab[] => useSlot('settings.tab')
  .filter(entry => tabs.includes(entry.id) && (entry.data as SettingsTabData | undefined)?.rail)
  .map(entry => ({id: entry.id as Tab, ...(entry.data as SettingsTabData).rail!}));

/* The Admin tab to show when leaving the People page: the company's default unless it is a People tab. */
export function shownAdminTab(tabs: string[], fallback: string, exclude: readonly string[] = []) {
  const excluded = (name: string) => PEOPLE_TABS.includes(name) || exclude.includes(name);
  return !excluded(fallback) ? fallback : tabs.find(name => !excluded(name)) || fallback;
}

/* ADR 0178 amendment 2026-10-20: the Account pane is an identity block and five rows.
 * Each row opens its own page inside the drawer; the page title takes focus, and the back
 * control or Escape returns to the list. The route's `section` names the open page, so a link
 * to an old section opens the page that now holds it. */
// An extension's pages (slot account.page) follow Notifications.
export const accountPages = (): [AccountPage, string][] => [['appearance', 'Appearance'], ['notifications', 'Notifications'],
  // ADR 0305: dictation and read-aloud choices; the page id stays read-aloud for old links.
  ['read-aloud', 'Voice'],
  ...extensionPages().map(page => [page.id, page.name] as [AccountPage, string]),
  ['privacy', 'Privacy'], ['announcements', 'Announcements'], ['help', 'Help and about']];

// The old section names and element ids, each mapped to the page that holds its item now. An `account.help` entry
// names the old sections of its part of the Help page (`sections`).
export const accountSections = (): Record<string, AccountPage> => ({
  'appearance': 'appearance', 'preferences': 'appearance', 'timezone': 'appearance', 'account-timezone': 'appearance',
  'notifications': 'notifications', 'alerts': 'notifications', 'alerts-settings': 'notifications',
  'read-aloud': 'read-aloud', 'voice': 'read-aloud',
  ...Object.fromEntries(extensionPages().flatMap(page => page.sections.map(section => [section, page.id]))),
  'privacy': 'privacy', 'activity': 'privacy', 'account-activity-notice': 'privacy',
  'announcements': 'announcements', 'company-announcements': 'announcements',
  'help': 'help', 'about': 'help', 'account-about': 'help', 'updates': 'help', 'whats-new': 'help',
  ...Object.fromEntries(useSlot('account.help').flatMap(entry => ((entry.data as {sections?: string[]} | undefined)?.sections ?? [])
    .map(section => [section, 'help' as AccountPage])))});

export const accountPageOf = (section: string | null | undefined): AccountPage | null => section && accountSections()[section] || null;

/* The old sections that left Account: they open the Shared page, or the new place that an extension names for its own
 * old sections (an `account.page` entry with `moved`). */
export function movedAccountSection(section: string | null | undefined): {drawer: 'apps'} | MovedSection | null {
  if (section === 'published-apps' || section === 'account-published-apps') return {drawer: 'apps'};
  if (!section) return null;
  for (const entry of useSlot('account.page')) {
    const moved = (entry.data as {moved?: Record<string, MovedSection>}).moved?.[section];
    if (moved) return moved;
  }
  return null;
}

export function desktopNote(shell: Shell) {
  const desktop = shell.desktop;
  return desktop.locked_down ? slotText('desktop.locked-note', LOCKED_DESKTOP)
    : !desktop.configured ? 'The desktop isn\'t set up for your company yet. Ask whoever runs Dezk for your company.'
    : desktop.renewable ? 'Sessions last up to 30 minutes and end after five minutes idle.'
    : 'Desktop sessions here last 30 seconds.';
}

/** Resolve offered extension drawers, rails, tabs, and notices from bootstrap + slot registry. */
export function resolveShellCaps(data: Bootstrap) {
  const drawerSlots = useSlot('shell.drawer');
  const railSlots = useSlot('shell.rail');
  const approvalSlots = useSlot('approval.card');
  const settingsSlots = useSlot('settings.tab');
  const connectionSlots = useSlot('connections.section');
  const accountPageSlots = useSlot('account.page');
  return useMemo(() => {
    const {shell, snapshots, notices} = data;
    const pages = accountPageSlots
      .filter(entry => 'name' in (entry.data as AccountPageEntry))
      .map(entry => ({id: entry.id, ...entry.data as Extract<AccountPageEntry, {name: string}>, render: entry.render}));
    const commandPages = pages.filter(page => page.command);
    const drawers = drawerSlots
      .filter(entry => (entry.data as ShellDrawer).shown(shell))
      .map(entry => ({id: entry.id as Drawer, ...entry.data as ShellDrawer}));
    const rails = railSlots
      .filter(entry => (entry.data as ShellRail).shown(shell))
      .map(entry => ({id: entry.id, ...entry.data as ShellRail}));
    // docs/editions.md (amendment of 2026-11-26): an extension's approval list and its notices come from its slot entries.
    const approvalRoutes = approvalSlots.map(entry => (entry.data as ApprovalListData | undefined)?.routes?.(shell)).find(Boolean);
    const settingsNotices = settingsSlots.map(entry => [entry.id, (entry.data as SettingsTabData | undefined)?.notice?.(data)] as const)
      .filter((item): item is readonly [string, string] => Boolean(item[1]));
    // docs/editions.md: the Admin tabs that this edition has a panel for: the open tabs and the offered tabs of an extension.
    // The shell may list a tab that the edition does not have; the page then shows no tab for it.
    const extensionTabs = settingsSlots.map(entry => entry.id);
    // A member who neither edits the network policy nor decides its access requests sees the Network tab only for an
    // offered section of an extension or a notice: the tab would otherwise be empty.
    const networkSections = connectionSlots.filter(entry => (entry.data as {place?: string} | undefined)?.place === 'network-tab');
    const network = snapshots.network as {can_edit_policy?: boolean; egress_action?: string} | null | undefined;
    const networkEmpty = network?.can_edit_policy === false && !network.egress_action && !networkSections.length && !notices.network;
    const companyTabs = shell.company_tabs.filter(name => ((TABS as readonly string[]).includes(name) || extensionTabs.includes(name))
      && !(name === 'network' && networkEmpty));
    const companyTab = companyTabs.includes(shell.company_tab) ? shell.company_tab : companyTabs[0] ?? shell.company_tab;
    const railTabs = settingsSlots
      .filter(entry => companyTabs.includes(entry.id) && (entry.data as SettingsTabData | undefined)?.rail)
      .map(entry => ({id: entry.id as Tab, ...(entry.data as SettingsTabData).rail!}));
    const peopleTabs = companyTabs.filter(name => PEOPLE_TABS.includes(name));
    return {commandPages, drawers, rails, approvalRoutes, settingsNotices, companyTabs, companyTab, railTabs, peopleTabs};
  }, [data, accountPageSlots, drawerSlots, railSlots, approvalSlots, settingsSlots, connectionSlots]);
}
export type ShellCaps = ReturnType<typeof resolveShellCaps>;

export function useListedBots() {
  const [listed, setListed] = useState<ListedBots>(() => (window as Window & {__platformBots?: ListedBots}).__platformBots || {bots: [], current: null});
  useEffect(() => {
    const changed = (event: Event) => setListed((event as CustomEvent<ListedBots>).detail);
    window.addEventListener('platform-bots', changed);
    return () => window.removeEventListener('platform-bots', changed);
  }, []);
  return listed;
}

export function useIsAssistantBot(enabled: boolean) {
  const compute = (detail?: ListedBots) => {
    if (!enabled) return false;
    const state = detail ?? (window as Window & {__platformBots?: ListedBots}).__platformBots;
    return Boolean(state && state.bots.find(bot => bot.id === state.current)?.kind);
  };
  const [isAssistant, setIsAssistant] = useState<boolean>(() => compute());
  useEffect(() => {
    setIsAssistant(compute());
    if (!enabled) return;
    const changed = (event: Event) => setIsAssistant(compute((event as CustomEvent<ListedBots>).detail));
    window.addEventListener('platform-bots', changed);
    return () => window.removeEventListener('platform-bots', changed);
  }, [enabled]);
  return isAssistant;
}

/* Whether the body carries a class another controller sets (a room page), read live. */
export function useBodyClass(name: string) {
  return useSyncExternalStore(listener => {
    const observer = new MutationObserver(listener);
    observer.observe(document.body, {attributes: true, attributeFilter: ['class']});
    return () => observer.disconnect();
  }, () => document.body.classList.contains(name), () => false);
}
