/* Shell-level policy sync, panel event listeners, route/drawer effects, and TopBar company page list. */
import {useEffect, useRef, useState, type MutableRefObject} from 'react';
import type {AccountPage, Bootstrap} from '../app-types';
import {PANEL_EVENT, type PanelDetail, type PanelView} from '../assistant-about';
import {setDictation, setWakeWordPolicy} from '../dictation';
import {setPagesAllowed} from '../page-preview';
import type {PaneSpec} from '../pane-spec';
import {setRailView, type RailView} from '../rail-sections';
import {setReadAloudCompany} from '../read-aloud';
import {formatRoute, parseRoute, type Drawer, type Tab} from '../route';
import type {SecurityOverview} from '../security';
import {loadSetup} from '../setup-todos';
import {useSlot} from '../slots';
import {setStreamingDictation} from '../speech-stream';
import {accountPageOf, movedAccountSection, pageOfOldDrawer, PEOPLE_TABS, type PanelState, type PanelViewKey, type ResolvedRailTab, type ShellCaps} from './shell';

export function useShellPolicies(data: Bootstrap) {
  const {shell} = data;
  useEffect(() => setPagesAllowed(Boolean(shell.pages), Boolean(shell.page_publishing), shell, Boolean(shell.file_sharing)),
    [shell.pages, shell.page_publishing, shell, shell.file_sharing]);
  // ADR 0305: read-aloud follows the company's browser voice setting and keeps this member's choices apart.
  const voiceOwner = data.account.memberships.find(item => item.selected)?.id || '';
  useEffect(() => setReadAloudCompany(shell.voice?.browser_voices, voiceOwner, Boolean(shell.voice?.provider_voice),
    shell.voice?.voice_name || '', shell.voice?.voice_choices || []),
    [shell.voice?.browser_voices, voiceOwner, shell.voice?.provider_voice, shell.voice?.voice_name, shell.voice?.voice_choices]);
  useEffect(() => setDictation(shell.voice?.dictation), [shell.voice?.dictation]);
  useEffect(() => setWakeWordPolicy(shell.voice?.wake_word ?? shell.voice?.dictation), [shell.voice?.wake_word, shell.voice?.dictation]);
  useEffect(() => setStreamingDictation(shell.voice?.streaming_dictation), [shell.voice?.streaming_dictation]);
}

export function useAssistantPanel(
  simple: boolean,
  phone: boolean,
  setSimplePanel: (view: PanelViewKey | null) => void,
  setPanel: (state: PanelState) => void,
) {
  const [openAssistants, setOpenAssistants] = useState<string[]>([]);
  const [assistantView, setAssistantView] = useState<PanelView>('about');
  const assistantOpen = openAssistants.length > 0;
  useEffect(() => {
    const listen = (event: Event) => {
      const detail = (event as CustomEvent<PanelDetail>).detail || {};
      const which = detail.assistant;
      if (which && detail.open !== undefined)
        setOpenAssistants(list => detail.open ? [...list.filter(item => item !== which), which] : list.filter(item => item !== which));
      if (detail.view) setAssistantView(detail.view);
      if (detail.show) { if (simple) setSimplePanel('computer'); else setPanel('panel-shown'); }
      if (detail.hide && phone) { if (simple) setSimplePanel(null); else setPanel('panel-hidden'); }
    };
    window.addEventListener(PANEL_EVENT, listen);
    return () => window.removeEventListener(PANEL_EVENT, listen);
  }, [simple, phone]);
  // A newly opened assistant starts at About.
  useEffect(() => { if (!assistantOpen) setAssistantView('about'); }, [assistantOpen]);
  return {assistantOpen, assistantView, setAssistantView};
}

export function usePanelEvents({
  simple, setSimplePanel, setPanelView, setPanel, setDrawer, setManageOpen, showPanelView, openComputer,
}: {
  simple: boolean;
  setSimplePanel: (view: PanelViewKey | null) => void;
  setPanelView: (view: PanelViewKey) => void;
  setPanel: (state: PanelState) => void;
  setDrawer: (drawer: Drawer | null) => void;
  setManageOpen: (open: boolean) => void;
  showPanelView: (view: PanelViewKey) => void;
  openComputer: () => void;
}) {
  const simpleNow = useRef(simple);
  simpleNow.current = simple;
  // How many of the shown agent's skills have a newer revision, from the Skills tab's read.
  const [skillUpdates, setSkillUpdates] = useState(0);
  useEffect(() => {
    const counted = (event: Event) => setSkillUpdates(Number((event as CustomEvent<{count?: number}>).detail?.count) || 0);
    window.addEventListener('platform:skill-updates', counted);
    return () => window.removeEventListener('platform:skill-updates', counted);
  }, []);
  useEffect(() => {
    const edit = () => { if (simpleNow.current) setSimplePanel('edit'); else { setPanelView('edit'); setPanel('panel-shown'); } setDrawer(null); };
    const skills = () => { if (simpleNow.current) setSimplePanel('skills'); else { setPanelView('skills'); setPanel('panel-shown'); } setDrawer(null); };
    window.addEventListener('platform:bot-edit', edit);
    window.addEventListener('platform:bot-skills', skills);
    return () => { window.removeEventListener('platform:bot-edit', edit); window.removeEventListener('platform:bot-skills', skills); };
  }, []);
  // A restart hint or an older link opens the Computer tab with Manage computer open.
  const manageHandlersRef = useRef({showPanelView, openComputer, setManageOpen});
  manageHandlersRef.current = {showPanelView, openComputer, setManageOpen};
  useEffect(() => {
    const manage = () => {
      manageHandlersRef.current.showPanelView('computer');
      manageHandlersRef.current.openComputer();
      manageHandlersRef.current.setManageOpen(true);
      requestAnimationFrame(() => document.getElementById('manage-computer')?.scrollIntoView({block: 'nearest'}));
    };
    window.addEventListener('platform:manage-computer', manage);
    return () => window.removeEventListener('platform:manage-computer', manage);
  }, []);
  return skillUpdates;
}

export function useDrawerNavigation({
  data, initial, caps, opener, setExpanded,
}: {
  data: Bootstrap;
  initial: ReturnType<typeof parseRoute>;
  caps: ShellCaps;
  opener: MutableRefObject<Element | null>;
  setExpanded: (expanded: boolean) => void;
}) {
  const {shell, member, notices} = data;
  const {drawers, companyTabs, companyTab} = caps;
  // An old link to a drawer that is now an extension's Account page opens that page.
  const oldPage = pageOfOldDrawer(initial.drawer);
  const opening: Drawer | null = (oldPage ? 'account' : initial.drawer)
    || (notices.connector ? 'connectors' : null)
    || (shell.settings && (notices.settings || notices.network || notices.connector_result) ? 'settings' : null);
  const [drawer, setDrawer] = useState<Drawer | null>(opening);
  // The open Account page, carried in the route's section.
  const [accountPage, setAccountPage] = useState<AccountPage | null>(oldPage ? oldPage.id : initial.drawer === 'account' ? accountPageOf(initial.section) : null);
  const [tab, setTab] = useState<Tab>(initial.tab && companyTabs.includes(initial.tab) ? initial.tab : companyTab);

  const extensionDrawer = (name: Drawer | null) => drawers.some(item => item.id === name);
  const available = (name: Drawer) => name === 'connectors' || name === 'account' || (name === 'apps' && Boolean(member))
    || (name === 'alerts' && Boolean(shell.alerts && member))
    || (shell.chat && name === 'chat-bots')
    || extensionDrawer(name) || (name === 'settings' && shell.settings) || (name === 'activity' && Boolean(shell.activity));

  function open(name: Drawer) {
    if (!available(name)) return;
    opener.current = document.activeElement;
    if (name === 'account') setAccountPage(null);
    setDrawer(name);
  }
  function close(restoreFocus = false) {
    setDrawer(null);
    if (restoreFocus) {
      const target = opener.current instanceof HTMLElement && opener.current.getClientRects().length
        ? opener.current : document.getElementById('open-navigation');
      (target as HTMLElement | null)?.focus();
    }
  }
  function toggleDrawer(name: Drawer, active = drawer === name) {
    if (active) { close(true); return; }
    open(name);
  }
  /* A link to an Account section that moved opens its new place, when this member may open it. */
  function followMoved(section: string | null) {
    const moved = movedAccountSection(section);
    if (!moved) return false;
    // The next frame: on the first load this runs before the panel's listener is attached.
    if ('manage' in moved) { if (!member) return false; requestAnimationFrame(() => window.dispatchEvent(new CustomEvent('platform:manage-computer'))); return true; }
    if (moved.drawer === 'apps' && available('apps')) { setDrawer('apps'); return true; }
    if (moved.drawer === 'settings' && available('settings') && shell.company_tabs.includes(moved.tab)) { setTab(moved.tab); setDrawer('settings'); return true; }
    return false;
  }
  /* The breadcrumb's list: the rail shows it and its current item takes focus. */
  function crumbList(view: RailView) {
    setDrawer(null);
    setRailView(view);
    requestAnimationFrame(() => document.querySelector<HTMLElement>(view === 'rooms'
      ? '#navigation-rail [data-room][aria-current="page"], #navigation-rail [data-room]'
      : '#navigation-rail .bot-item.active, #navigation-rail .bot-item')?.focus());
  }

  // The setup list and its badges read once at start and again when the Overview opens.
  const setupInitialized = useRef(false);
  useEffect(() => {
    if (!shell.company_tabs.includes('overview')) return;
    if (!setupInitialized.current || (drawer === 'settings' && tab === 'overview')) {
      setupInitialized.current = true;
      void loadSetup();
    }
  }, [drawer, tab]);
  useEffect(() => { if (initial.drawer === 'account') followMoved(initial.section); }, []);
  // ADR 0201: an app opened in a pane from Computers is shown at once, not under the drawer.
  useEffect(() => {
    const opened = (event: Event) => { if ((event as CustomEvent<PaneSpec>).detail?.kind === 'app') setDrawer(null); };
    window.addEventListener('platform-open-beside', opened);
    return () => window.removeEventListener('platform-open-beside', opened);
  }, []);
  // The route follows the drawer and tab without a history entry or a hashchange.
  useEffect(() => {
    const route = parseRoute(location.hash), sectioned = drawer === 'settings' && (tab === 'security' || tab === 'network');
    const next = formatRoute({...route, drawer, tab: drawer === 'settings' ? tab : null,
      section: sectioned ? route.section : drawer === 'account' ? accountPage : null});
    if (next !== location.hash.replace(/^#/, '')) history.replaceState(null, '', next ? '#' + next : location.pathname + location.search);
  }, [drawer, tab, accountPage]);
  useEffect(() => {
    const follow = () => {
      const route = parseRoute(location.hash);
      if (route.drawer === 'account' && followMoved(route.section)) return;
      const old = pageOfOldDrawer(route.drawer);
      if (old) { if (member) { setAccountPage(old.id); setDrawer('account'); } return; }
      setDrawer(route.drawer && available(route.drawer) ? route.drawer : null);
      if (route.tab && companyTabs.includes(route.tab)) setTab(route.tab);
      if (route.drawer === 'account') setAccountPage(accountPageOf(route.section));
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      // A modal box (the About box) closes by itself and leaves the drawer under it open.
      if ((event.target as Element | null)?.closest?.('dialog[open]')) return;
      // An open menu inside a drawer closes first, not the whole drawer (GUI sweep).
      const menu = (event.target as Element | null)?.closest?.('details[open]');
      if (menu && menu.closest('.drawer')) { menu.removeAttribute('open'); menu.querySelector<HTMLElement>('summary')?.focus(); return; }
      close(true); setExpanded(false);
    };
    const shut = () => close();
    window.addEventListener('hashchange', follow);
    window.addEventListener('platform:close-drawer', shut);
    document.addEventListener('keydown', escape);
    return () => { window.removeEventListener('hashchange', follow); window.removeEventListener('platform:close-drawer', shut); document.removeEventListener('keydown', escape); };
  }, []);
  // Leaving a full page (such as Admin) shows the chat again at the place it was (GUI sweep).
  const lastDrawer = useRef<Drawer | null>(drawer);
  useEffect(() => {
    const was = lastDrawer.current; lastDrawer.current = drawer;
    const page = (name: Drawer | null) => name === 'settings' || extensionDrawer(name) || name === 'activity' || name === 'apps';
    if (!page(was) && page(drawer)) window.dispatchEvent(new CustomEvent('platform-chat-hidden'));
    if (page(was) && !page(drawer)) window.dispatchEvent(new CustomEvent('platform-chat-shown'));
  }, [drawer]);
  useEffect(() => {
    if (drawer) window.dispatchEvent(new CustomEvent('platform:drawer-opened', {detail: {drawer}}));
    const drawerElement = drawer ? document.getElementById(drawer) : null;
    // A drawer may name the control that takes focus (the Account pane's first row or open page title).
    (drawerElement?.querySelector<HTMLElement>('[data-autofocus]') || drawerElement?.querySelector<HTMLElement>('input,button.secondary,select,textarea'))?.focus?.();
  }, [drawer]);

  return {drawer, setDrawer, accountPage, setAccountPage, tab, setTab, extensionDrawer, open, close, toggleDrawer, crumbList};
}

export function buildCompanyPages(
  shell: Bootstrap['shell'],
  companyTabs: Tab[],
  railTabs: ResolvedRailTab[],
  setTab: (tab: Tab) => void,
  open: (drawer: Drawer) => void,
) {
  if (!shell.settings) return [];
  return companyTabs.map(name => ({
    // The owner (2026-10-24): Go to says "Security settings" for the Security tab.
    label: name === 'people' || railTabs.some(item => item.id === name) ? shell.company_tab_labels[name]
      : `${PEOPLE_TABS.includes(name) ? 'People' : 'Admin'} › ${name === 'security' ? 'Security settings' : shell.company_tab_labels[name]}`,
    open: () => { setTab(name); open('settings'); },
  })).concat(companyTabs.includes('security') ? useSlot('security.overview').flatMap(entry => {
    // An extension's Security section opens through the route, which the drawer and the Security tab both follow.
    const {goTo, section} = entry.data as SecurityOverview;
    return goTo && section ? [{label: `Admin › ${goTo}`, open: () => {
      location.hash = formatRoute({...parseRoute(location.hash), drawer: 'settings', tab: 'security', section}); }}] : [];
  }) : []);
}
