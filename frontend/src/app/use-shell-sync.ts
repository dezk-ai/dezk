/* Shell-level policy sync, panel event listeners, route/drawer effects, and TopBar company page list. */
import {useCallback, useEffect, useRef, useState, type MutableRefObject} from 'react';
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
import {accountPageOf, agentSectionOf, isNonBotView, movedAccountSection, pageOfOldDrawer, PEOPLE_TABS, type AgentSection, type PanelState, type ResolvedRailTab, type ShellCaps} from './shell';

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
  setSimplePanelOpen: (open: boolean) => void,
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
      if (detail.show) { if (simple) setSimplePanelOpen(true); else setPanel('panel-shown'); }
      if (detail.hide && phone) { if (simple) setSimplePanelOpen(false); else setPanel('panel-hidden'); }
    };
    window.addEventListener(PANEL_EVENT, listen);
    return () => window.removeEventListener(PANEL_EVENT, listen);
  }, [simple, phone]);
  // A newly opened assistant starts at About.
  useEffect(() => { if (!assistantOpen) setAssistantView('about'); }, [assistantOpen]);
  return {assistantOpen, assistantView, setAssistantView};
}

export function usePanelEvents({
  chatEnabled, drawerRef, opener, pendingBotActionRef, setAgentSection, setDrawer, setManageOpen, openComputer,
}: {
  chatEnabled: boolean;
  drawerRef: MutableRefObject<Drawer | null>;
  opener: MutableRefObject<Element | null>;
  pendingBotActionRef: MutableRefObject<string | null>;
  setAgentSection: (section: AgentSection) => void;
  setDrawer: (drawer: Drawer | null) => void;
  setManageOpen: (open: boolean) => void;
  openComputer: () => void;
}) {
  // How many of the shown agent's skills have a newer revision, from the Agent settings Skills tab.
  const [skillUpdates, setSkillUpdates] = useState(0);
  useEffect(() => {
    const counted = (event: Event) => setSkillUpdates(Number((event as CustomEvent<{count?: number}>).detail?.count) || 0);
    window.addEventListener('platform:skill-updates', counted);
    return () => window.removeEventListener('platform:skill-updates', counted);
  }, []);
  useEffect(() => {
    const captureOpener = (preferred?: Element | null) => {
      if (preferred instanceof HTMLElement && preferred !== document.body && !document.getElementById('agent-settings')?.contains(preferred)) {
        opener.current = preferred;
        return;
      }
      const active = document.activeElement;
      if (active && active !== document.body && !document.getElementById('agent-settings')?.contains(active)) opener.current = active;
      else if (drawerRef.current !== 'agent-settings') opener.current = null;
    };
    const edit = (event: Event) => {
      if (!chatEnabled || isNonBotView()) return;
      const detail = (event as CustomEvent)?.detail;
      captureOpener(detail?.opener);
      const action = detail?.action;
      const section: AgentSection = detail?.section === 'routines' || detail?.section === 'skills' ? detail.section : 'edit';
      if (drawerRef.current === 'agent-settings' && action === 'reset') {
        pendingBotActionRef.current = null;
        setAgentSection('edit');
        requestAnimationFrame(() => {
          document.querySelector<HTMLElement>('#chat-bot-edit [role="group"][aria-label="Confirm"] button')?.focus();
        });
        return;
      }
      pendingBotActionRef.current = action === 'reset' || action === 'delete' ? action : null;
      setAgentSection(action === 'reset' ? 'edit' : section);
      setDrawer('agent-settings');
    };
    const skills = () => {
      if (!chatEnabled || isNonBotView()) return;
      captureOpener();
      pendingBotActionRef.current = null;
      setAgentSection('skills');
      setDrawer('agent-settings');
    };
    window.addEventListener('platform:bot-edit', edit);
    window.addEventListener('platform:bot-skills', skills);
    return () => { window.removeEventListener('platform:bot-edit', edit); window.removeEventListener('platform:bot-skills', skills); };
  }, [chatEnabled]);
  // A restart hint or an older link opens the Computer panel with Manage computer open.
  const manageHandlersRef = useRef({openComputer, setManageOpen});
  manageHandlersRef.current = {openComputer, setManageOpen};
  useEffect(() => {
    const manage = () => {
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
  data, initial, caps, opener, pendingBotActionRef, setExpanded,
}: {
  data: Bootstrap;
  initial: ReturnType<typeof parseRoute>;
  caps: ShellCaps;
  opener: MutableRefObject<Element | null>;
  pendingBotActionRef: MutableRefObject<string | null>;
  setExpanded: (expanded: boolean) => void;
}) {
  const {shell, member, notices} = data;
  const {drawers, companyTabs, companyTab} = caps;
  const extensionDrawer = (name: Drawer | null) => drawers.some(item => item.id === name);
  const available = (name: Drawer) => name === 'connectors' || name === 'account' || (name === 'apps' && Boolean(member))
    || (name === 'alerts' && Boolean(shell.alerts && member))
    || (shell.chat && (name === 'chat-bots' || name === 'agent-settings'))
    || extensionDrawer(name) || (name === 'settings' && shell.settings) || (name === 'activity' && Boolean(shell.activity));
  // An old link to a drawer that is now an extension's Account page opens that page.
  const oldPage = pageOfOldDrawer(initial.drawer);
  const opening: Drawer | null = (oldPage ? 'account' : initial.drawer)
    || (notices.connector ? 'connectors' : null)
    || (shell.settings && (notices.settings || notices.network || notices.connector_result) ? 'settings' : null);
  const validOpening: Drawer | null = opening && available(opening) ? opening : null;
  const [drawer, setDrawer] = useState<Drawer | null>(validOpening);
  const drawerRef = useRef<Drawer | null>(drawer);
  drawerRef.current = drawer;
  // The open Account page or Agent settings tab, carried in the route's section.
  const [accountPage, setAccountPage] = useState<AccountPage | null>(oldPage ? oldPage.id : validOpening === 'account' ? accountPageOf(initial.section) : null);
  const [agentSection, setAgentSection] = useState<AgentSection>(validOpening === 'agent-settings' ? agentSectionOf(initial.section) : 'edit');
  const [tab, setTab] = useState<Tab>(initial.tab && companyTabs.includes(initial.tab) ? initial.tab : companyTab);

  const extensionDrawerRef = useRef(extensionDrawer);
  extensionDrawerRef.current = extensionDrawer;
  const availableRef = useRef(available);
  availableRef.current = available;
  function firstVisibleFallback() {
    for (const id of ['agent-pill', 'chat-agent-settings', 'show-panel', 'open-navigation']) {
      const el = document.getElementById(id);
      if (el instanceof HTMLElement && el.getClientRects().length) return el;
    }
    return null;
  }
  const open = useCallback((name: Drawer) => {
    if (!availableRef.current(name)) return;
    const active = document.activeElement;
    opener.current = active && active !== document.body ? active : null;
    if (name === 'account') setAccountPage(null);
    setDrawer(name);
  }, []);
  const close = useCallback((restoreFocus = false) => {
    const closing = drawerRef.current;
    const closingAgent = closing === 'agent-settings';
    setDrawer(null);
    if (restoreFocus) {
      const target = opener.current instanceof HTMLElement && opener.current !== document.body && opener.current.isConnected && opener.current.getClientRects().length
        ? opener.current : (closingAgent ? firstVisibleFallback() : (closing === 'chat-bots' ? document.getElementById('new-bot') : firstVisibleFallback()));
      if (target) {
        target.dataset.quietTooltip = '';
        try { target.focus({preventScroll: true}); }
        finally { delete target.dataset.quietTooltip; }
      }
    }
  }, []);
  const toggleDrawer = useCallback((name: Drawer, active = drawerRef.current === name) => {
    if (active) { close(true); return; }
    open(name);
  }, [open, close]);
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
    const opened = (event: Event) => {
      const kind = (event as CustomEvent<PaneSpec>).detail?.kind;
      if (kind === 'app') setDrawer(null);
      else if (kind === 'skill') setDrawer(prev => (prev === 'agent-settings' ? null : prev));
    };
    window.addEventListener('platform-open-beside', opened);
    return () => window.removeEventListener('platform-open-beside', opened);
  }, []);
  // The route follows the drawer and tab without a history entry or a hashchange.
  useEffect(() => {
    const route = parseRoute(location.hash), sectioned = drawer === 'settings' && (tab === 'security' || tab === 'network');
    const next = formatRoute({...route, drawer, tab: drawer === 'settings' ? tab : null,
      section: sectioned ? route.section : drawer === 'account' ? accountPage : drawer === 'agent-settings' ? agentSection : null});
    if (next !== location.hash.replace(/^#/, '')) history.replaceState(null, '', next ? '#' + next : location.pathname + location.search);
  }, [drawer, tab, accountPage, agentSection]);
  useEffect(() => {
    const follow = () => {
      const route = parseRoute(location.hash);
      if (route.drawer === 'account' && followMoved(route.section)) return;
      const old = pageOfOldDrawer(route.drawer);
      if (old) { if (member) { setAccountPage(old.id); setDrawer('account'); } return; }
      if (route.drawer === 'agent-settings' && isNonBotView()) { setDrawer(null); return; }
      setDrawer(route.drawer && available(route.drawer) ? route.drawer : null);
      if (route.tab && companyTabs.includes(route.tab)) setTab(route.tab);
      if (route.drawer === 'account') setAccountPage(accountPageOf(route.section));
      if (route.drawer === 'agent-settings') setAgentSection(agentSectionOf(route.section));
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      const target = event.target as Element | null;
      // A modal box (the About box, confirmation modal) closes by itself and leaves the drawer under it open.
      if (target?.closest?.('dialog[open]')) return;
      const modalDialog = target?.closest?.('[role="dialog"][aria-modal="true"]');
      if (modalDialog && !modalDialog.classList.contains('drawer')) return;
      if ([...document.querySelectorAll('dialog[open], [role="dialog"][aria-modal="true"]:not(.drawer)')]
        .some(el => el.isConnected && !el.hasAttribute('hidden') && el.getClientRects().length > 0)) return;
      if (!drawerRef.current) { setExpanded(false); return; }
      // An open menu inside a drawer closes first, not the whole drawer (GUI sweep).
      const menu = target?.closest?.('details[open]');
      if (menu && menu.closest('.drawer')) { menu.removeAttribute('open'); menu.querySelector<HTMLElement>('summary')?.focus(); return; }
      close(true); setExpanded(false);
    };
    const shut = (event: Event) => close(Boolean((event as CustomEvent)?.detail?.restoreFocus));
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
    if (was === 'agent-settings' && drawer !== 'agent-settings') {
      pendingBotActionRef.current = null;
      window.dispatchEvent(new CustomEvent('platform:agent-settings-closed'));
    }
  }, [drawer]);
  useEffect(() => {
    if (drawer && drawer !== 'agent-settings') window.dispatchEvent(new CustomEvent('platform:drawer-opened', {detail: {drawer}}));
    const drawerElement = drawer ? document.getElementById(drawer) : null;
    if (!drawerElement) return;
    if (drawer === 'agent-settings' && pendingBotActionRef.current) {
      const action = pendingBotActionRef.current;
      pendingBotActionRef.current = null;
      if (action === 'reset') {
        requestAnimationFrame(() => {
          document.querySelector<HTMLElement>('#chat-bot-edit [role="group"][aria-label="Confirm"] button')?.focus();
        });
      }
      return;
    }
    if (drawerElement.contains(document.activeElement)) return;
    // A drawer may name the control that takes focus (the Account pane's first row or open page title).
    (drawerElement.querySelector<HTMLElement>('[data-autofocus]') || drawerElement.querySelector<HTMLElement>('input,button.secondary,select,textarea'))?.focus?.(drawer === 'agent-settings' ? {preventScroll: true} : undefined);
  }, [drawer]);

  return {drawer, drawerRef, setDrawer, accountPage, setAccountPage, agentSection, setAgentSection, tab, setTab, extensionDrawer, open, close, toggleDrawer, crumbList};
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
