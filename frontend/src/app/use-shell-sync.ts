/* Shell-level policy sync, panel event listeners, route/drawer effects, and TopBar company page list. */
import {useCallback, useEffect, useRef, useState, type MutableRefObject} from 'react';
import type {AccountPage, Bootstrap} from '../app-types';
import {setDictation, setWakeWordPolicy} from '../dictation';
import {setPagesAllowed} from '../page-preview';
import type {PaneSpec} from '../pane-spec';
import {setRailView, type RailView} from '../rail-sections';
import {setReadAloudCompany} from '../read-aloud';
import {isRightSidebarOverlay} from '../right-sidebar/model';
import {closeRightSidebarOverlay, dispatchRightSidebar, getRightSidebarState, openRightSidebarOverlay, useRightSidebarOverlay} from '../right-sidebar/store';
import {formatRoute, parseRoute, type Drawer, type Tab} from '../route';
import {librarySectionOf, type LibrarySection} from '../library-store';
import {routineInboxSectionOf, type RoutineInboxSection} from '../routine-inbox-store';
import type {SecurityOverview} from '../security';
import {loadSetup} from '../setup-todos';
import {classifyDrawer} from '../sidebar/model';
import {useSlot} from '../slots';
import {setStreamingDictation} from '../speech-stream';
import {accountPageOf, agentSectionOf, isNonBotView, movedAccountSection, pageOfOldDrawer, PEOPLE_TABS, type AgentSection, type ResolvedRailTab, type ShellCaps} from './shell';

export function useShellPolicies(data: Bootstrap) {
  const {shell} = data;
  useEffect(() => setPagesAllowed(Boolean(shell.pages), Boolean(shell.page_publishing), shell, Boolean(shell.file_sharing), shell.page_links ?? null),
    [shell.pages, shell.page_publishing, shell, shell.file_sharing, shell.page_links]);
  // ADR 0305: read-aloud follows the company's browser voice setting and keeps this member's choices apart.
  const voiceOwner = data.account.memberships.find(item => item.selected)?.id || '';
  useEffect(() => setReadAloudCompany(shell.voice?.browser_voices, voiceOwner, Boolean(shell.voice?.provider_voice),
    shell.voice?.voice_name || '', shell.voice?.voice_choices || []),
    [shell.voice?.browser_voices, voiceOwner, shell.voice?.provider_voice, shell.voice?.voice_name, shell.voice?.voice_choices]);
  useEffect(() => setDictation(shell.voice?.dictation, shell.voice?.dictation_engine),
    [shell.voice?.dictation, shell.voice?.dictation_engine]);
  useEffect(() => setWakeWordPolicy(shell.voice?.wake_word ?? shell.voice?.dictation), [shell.voice?.wake_word, shell.voice?.dictation]);
  useEffect(() => setStreamingDictation(shell.voice?.streaming_dictation), [shell.voice?.streaming_dictation]);
}

export function usePanelEvents({
  chatEnabled, drawerRef, opener, openedByKeyboard, pendingBotActionRef, setAgentSection, setDrawer, openComputer,
}: {
  chatEnabled: boolean;
  drawerRef: MutableRefObject<Drawer | null>;
  opener: MutableRefObject<Element | null>;
  openedByKeyboard: MutableRefObject<boolean>;
  pendingBotActionRef: MutableRefObject<string | null>;
  setAgentSection: (section: AgentSection) => void;
  setDrawer: (drawer: Drawer | null) => void;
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
        openedByKeyboard.current = Boolean(preferred.matches(':focus-visible'));
        return;
      }
      const active = document.activeElement;
      if (active && active !== document.body && !document.getElementById('agent-settings')?.contains(active)) {
        opener.current = active;
        openedByKeyboard.current = Boolean(active instanceof HTMLElement && active.matches(':focus-visible'));
      } else if (drawerRef.current !== 'agent-settings') {
        opener.current = null;
        openedByKeyboard.current = false;
      }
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
      pendingBotActionRef.current = action === 'reset' ? action : null;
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
  const manageHandlersRef = useRef({openComputer});
  manageHandlersRef.current = {openComputer};
  useEffect(() => {
    const manage = () => {
      manageHandlersRef.current.openComputer();
      dispatchRightSidebar({type: 'SET_MANAGE_COMPUTER', open: true});
      requestAnimationFrame(() => document.getElementById('manage-computer')?.scrollIntoView({block: 'nearest'}));
    };
    window.addEventListener('platform:manage-computer', manage);
    return () => window.removeEventListener('platform:manage-computer', manage);
  }, []);
  return skillUpdates;
}

export function useDrawerNavigation({
  data, initial, caps, opener, pendingBotActionRef,
}: {
  data: Bootstrap;
  initial: ReturnType<typeof parseRoute>;
  caps: ShellCaps;
  opener: MutableRefObject<Element | null>;
  pendingBotActionRef: MutableRefObject<string | null>;
}) {
  const {shell, member, notices} = data;
  const {drawers, companyTabs, companyTab} = caps;
  const extensionDrawer = (name: Drawer | null) => drawers.some(item => item.id === name);
  const available = (name: Drawer) => name === 'connectors' || name === 'account' || (name === 'apps' && Boolean(member))
    || (name === 'library' && Boolean(member))
    || (name === 'routines' && Boolean(member && shell.chat))
    || (name === 'alerts' && Boolean(shell.alerts && member))
    || (shell.chat && (name === 'chat-bots' || name === 'agent-settings'))
    || extensionDrawer(name) || (name === 'settings' && shell.settings) || (name === 'activity' && Boolean(shell.activity));
  // An old link to a drawer that is now an extension's Account page opens that page.
  const oldPage = pageOfOldDrawer(initial.drawer);
  const opening: Drawer | null = (oldPage ? 'account' : initial.drawer)
    || (notices.connector ? 'connectors' : null)
    || (shell.settings && (notices.settings || notices.network || notices.connector_result) ? 'settings' : null);
  const validOpening: Drawer | null = opening && available(opening) ? opening : null;
  // Overlay drawers (Alerts, Connections) live exclusively in the right-sidebar store.
  const [drawer, setDrawer] = useState<Drawer | null>(validOpening && !isRightSidebarOverlay(validOpening) ? validOpening : null);
  const drawerRef = useRef<Drawer | null>(drawer);
  drawerRef.current = drawer;
  const rightOverlay = useRightSidebarOverlay();
  // The open Account page or Agent settings tab, carried in the route's section.
  const [accountPage, setAccountPage] = useState<AccountPage | null>(oldPage ? oldPage.id : validOpening === 'account' ? accountPageOf(initial.section) : null);
  const [agentSection, setAgentSection] = useState<AgentSection>(validOpening === 'agent-settings' ? agentSectionOf(initial.section) : 'edit');
  const [librarySection, setLibrarySection] = useState<LibrarySection>(validOpening === 'library' ? librarySectionOf(initial.section) : 'all');
  const [routineInboxSection, setRoutineInboxSection] = useState<RoutineInboxSection>(validOpening === 'routines' ? routineInboxSectionOf(initial.section) : 'inbox');
  const defaultNoticeTab: Tab | null = !notices.settings
    ? (notices.network && companyTabs.includes('network') ? 'network'
      : notices.connector_result && companyTabs.includes('connectors') ? 'connectors' : null)
    : null;
  const [tab, setTab] = useState<Tab>(initial.tab && companyTabs.includes(initial.tab) ? initial.tab : defaultNoticeTab ?? companyTab);

  const capsRef = useRef({drawers, companyTabs, shell, member});
  capsRef.current = {drawers, companyTabs, shell, member};
  const extDrawer = useCallback((name: Drawer | null) => capsRef.current.drawers.some(item => item.id === name), []);
  const isAvailable = useCallback((name: Drawer) => {
    const {drawers: d, shell: s, member: m} = capsRef.current;
    return name === 'connectors' || name === 'account' || (name === 'apps' && Boolean(m))
      || (name === 'library' && Boolean(m))
      || (name === 'routines' && Boolean(m && s.chat))
      || (name === 'alerts' && Boolean(s.alerts && m))
      || (s.chat && (name === 'chat-bots' || name === 'agent-settings'))
      || d.some(item => item.id === name) || (name === 'settings' && s.settings) || (name === 'activity' && Boolean(s.activity));
  }, []);

  const openedByKeyboard = useRef(false);
  const open = useCallback((name: Drawer) => {
    if (!isAvailable(name)) return;
    if (isRightSidebarOverlay(name)) {
      openRightSidebarOverlay(name);
      return;
    }
    closeRightSidebarOverlay(false);
    if (!drawerRef.current) {
      const activeEl = document.activeElement;
      openedByKeyboard.current = Boolean(activeEl && activeEl !== document.body && activeEl.matches(':focus-visible'));
      opener.current = activeEl && activeEl !== document.body ? activeEl : null;
    }
    if (name === 'account') setAccountPage(null);
    setDrawer(name);
  }, [isAvailable, opener]);
  const close = useCallback((restoreFocus = false) => {
    const closing = drawerRef.current;
    const hadOverlay = getRightSidebarState().overlay !== null;
    closeRightSidebarOverlay(restoreFocus && !closing);
    if (!closing && hadOverlay) return;
    const previous = opener.current;
    opener.current = null;
    setDrawer(null);
    if (restoreFocus) {
      const restoreTarget = (el: HTMLElement) => {
        el.dataset.quietTooltip = '';
        try { el.focus({preventScroll: true}); }
        finally { delete el.dataset.quietTooltip; }
        return document.activeElement === el;
      };
      if (previous instanceof HTMLElement && previous !== document.body && previous.isConnected && !previous.closest('[hidden]')) {
        if (restoreTarget(previous)) return;
      }
      const fallbacks: Record<string, readonly string[]> = {
        account: ['#account-button', '#open-navigation'],
        connectors: ['#plugins-button', '#open-navigation'],
        alerts: ['#alerts-button', '#open-navigation'],
        apps: ['#apps-button', '#advanced-button', '#open-navigation'],
        library: ['#library-button', '#open-navigation'],
        routines: ['#routines-button', '#open-navigation'],
        activity: ['#activity-button', '#advanced-button', '#open-navigation'],
        settings: ['#settings-button', '#people-button', '#advanced-button', '#open-navigation'],
        'agent-settings': ['#agent-pill', '#chat-agent-settings', '#show-panel', '#open-navigation'],
        'chat-bots': ['#new-bot', '#open-navigation'],
      };
      const selectors = (closing && fallbacks[closing])
        || (closing ? [`#${closing}-button`, '#open-navigation'] : ['#open-navigation']);
      for (const selector of selectors) {
        const el = document.querySelector<HTMLElement>(selector);
        if (!el || el.closest('[hidden]')) continue;
        if (restoreTarget(el)) return;
      }
    }
  }, [opener]);
  /* A link to an Account section that moved opens its new place, when this member may open it. */
  const followMoved = useCallback((section: string | null) => {
    const moved = movedAccountSection(section);
    if (!moved) return false;
    // The next frame: on the first load this runs before the panel's listener is attached.
    if ('manage' in moved) { if (!capsRef.current.member) return false; requestAnimationFrame(() => window.dispatchEvent(new CustomEvent('platform:manage-computer'))); return true; }
    if (moved.drawer === 'apps' && isAvailable('apps')) { closeRightSidebarOverlay(false); setDrawer('apps'); return true; }
    if (moved.drawer === 'settings' && isAvailable('settings') && capsRef.current.companyTabs.includes(moved.tab)) { closeRightSidebarOverlay(false); setTab(moved.tab); setDrawer('settings'); return true; }
    return false;
  }, [isAvailable]);
  /* The breadcrumb's list: the rail shows it and its current item takes focus. */
  const crumbList = useCallback((view: RailView) => {
    setDrawer(null);
    setRailView(view);
    requestAnimationFrame(() => document.querySelector<HTMLElement>(view === 'rooms'
      ? '#navigation-rail [data-room][aria-current="page"], #navigation-rail [data-room]'
      : '#navigation-rail .bot-item.active, #navigation-rail .bot-item')?.focus());
  }, []);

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
      if (kind === 'app' || kind === 'file') setDrawer(null);
      else if (kind === 'skill') setDrawer(prev => (prev === 'agent-settings' ? null : prev));
    };
    window.addEventListener('platform-open-beside', opened);
    return () => window.removeEventListener('platform-open-beside', opened);
  }, []);
  // The route follows the drawer and tab without a history entry or a hashchange.
  // Opening/closing drawers and Account pages update synchronously; rapid Admin tab switches coalesce
  // onto a macrotask so they do not block paint on FrameLoader::updateForSameDocumentNavigation.
  const routeMounted = useRef(false);
  const lastSyncedDrawer = useRef<Drawer | null>(drawer ?? rightOverlay);
  useEffect(() => {
    const routeDrawer = drawer ?? rightOverlay;
    const syncHash = () => {
      const currentHash = location.hash.replace(/^#/, '');
      const route = parseRoute(location.hash), sectioned = drawer === 'settings' && (tab === 'security' || tab === 'network');
      const next = formatRoute({...route, drawer: routeDrawer, tab: drawer === 'settings' ? tab : null,
        section: sectioned ? route.section : drawer === 'account' ? accountPage : drawer === 'agent-settings' ? agentSection : drawer === 'library' ? (librarySection === 'all' ? null : librarySection) : drawer === 'routines' ? (routineInboxSection === 'inbox' ? null : routineInboxSection) : null});
      if (next !== currentHash) history.replaceState(null, '', next ? '#' + next : location.pathname + location.search);
    };
    const prevDrawer = lastSyncedDrawer.current;
    lastSyncedDrawer.current = routeDrawer;
    const currentHash = location.hash.replace(/^#/, '');
    if (!routeMounted.current) {
      routeMounted.current = true;
      if (!routeDrawer && !currentHash) return;
      syncHash();
      return;
    }
    if (prevDrawer !== routeDrawer || routeDrawer !== 'settings') {
      syncHash();
      return;
    }
    const timer = setTimeout(syncHash, 0);
    window.addEventListener('pagehide', syncHash);
    return () => {
      clearTimeout(timer);
      window.removeEventListener('pagehide', syncHash);
    };
  }, [drawer, rightOverlay, tab, accountPage, agentSection, librarySection, routineInboxSection]);
  useEffect(() => {
    const follow = () => {
      const route = parseRoute(location.hash);
      if (route.drawer && isRightSidebarOverlay(route.drawer)) {
        setDrawer(null);
        if (isAvailable(route.drawer)) openRightSidebarOverlay(route.drawer);
        else closeRightSidebarOverlay(false);
        return;
      }
      closeRightSidebarOverlay(false);
      if (route.drawer === 'account' && followMoved(route.section)) return;
      const old = pageOfOldDrawer(route.drawer);
      if (old) { if (member) { setAccountPage(old.id); setDrawer('account'); } return; }
      if (route.drawer === 'agent-settings' && isNonBotView()) { setDrawer(null); return; }
      setDrawer(route.drawer && isAvailable(route.drawer) ? route.drawer : null);
      if (route.tab && capsRef.current.companyTabs.includes(route.tab)) setTab(route.tab);
      if (route.drawer === 'account') setAccountPage(accountPageOf(route.section));
      if (route.drawer === 'agent-settings') setAgentSection(agentSectionOf(route.section));
      if (route.drawer === 'library') setLibrarySection(librarySectionOf(route.section));
      if (route.drawer === 'routines') setRoutineInboxSection(routineInboxSectionOf(route.section));
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      const target = event.target as Element | null;
      // A modal box (native dialog, ConfirmButton modal, or account menu) closes by itself and leaves the drawer under it open.
      if (document.querySelector('dialog[open], .confirm-backdrop, #account-menu')) return;
      const modalDialog = target?.closest?.('[role="dialog"][aria-modal="true"]');
      if (modalDialog && !modalDialog.classList.contains('drawer')) return;
      if ([...document.querySelectorAll('dialog[open], [role="dialog"][aria-modal="true"]:not(.drawer)')]
        .some(el => el.isConnected && !el.hasAttribute('hidden') && el.getClientRects().length > 0)) return;
      const currentDrawer = drawerRef.current;
      const activeOverlay = getRightSidebarState().overlay;
      // 1. Centered modal drawer takes precedence over overlays and embedded pages underneath.
      if (currentDrawer && classifyDrawer(currentDrawer, capsRef.current.drawers.map(item => item.id)) === 'modal') {
        const menu = target?.closest?.('details[open]');
        if (menu && menu.closest('.drawer')) { event.preventDefault(); menu.removeAttribute('open'); menu.querySelector<HTMLElement>('summary')?.focus(); return; }
        event.preventDefault();
        close(true);
        dispatchRightSidebar({type: 'SET_SCREEN_EXPANDED', expanded: false});
        return;
      }
      // 2. Active right-sidebar overlay (Alerts or Connections) closes before an embedded page underneath.
      if (activeOverlay) {
        const menu = target?.closest?.(`#${activeOverlay} details[open]`);
        if (menu) {
          event.preventDefault();
          menu.removeAttribute('open');
          menu.querySelector<HTMLElement>('summary')?.focus();
          return;
        }
        event.preventDefault();
        closeRightSidebarOverlay(true);
        return;
      }
      // 3. Embedded page (Admin, Activity, Shared, extension pages).
      if (!currentDrawer) {
        dispatchRightSidebar({type: 'SET_SCREEN_EXPANDED', expanded: false});
        return;
      }
      // An open menu inside a drawer closes first, not the whole drawer (GUI sweep).
      const menu = target?.closest?.('details[open]');
      if (menu && menu.closest('.drawer')) { event.preventDefault(); menu.removeAttribute('open'); menu.querySelector<HTMLElement>('summary')?.focus(); return; }
      event.preventDefault();
      close(true);
      dispatchRightSidebar({type: 'SET_SCREEN_EXPANDED', expanded: false});
    };
    const shut = (event: Event) => close(Boolean((event as CustomEvent)?.detail?.restoreFocus));
    window.addEventListener('hashchange', follow);
    window.addEventListener('platform:close-drawer', shut);
    document.addEventListener('keydown', escape);
    return () => { window.removeEventListener('hashchange', follow); window.removeEventListener('platform:close-drawer', shut); document.removeEventListener('keydown', escape); };
  }, []);
  // Leaving a company page or Admin modal shows the chat again at the place it was (GUI sweep).
  const lastDrawer = useRef<Drawer | null>(drawer);
  useEffect(() => {
    const was = lastDrawer.current; lastDrawer.current = drawer;
    const page = (name: Drawer | null) => name === 'settings' || extDrawer(name) || name === 'activity' || name === 'apps' || name === 'library' || name === 'routines';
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
    if (!drawerElement) { openedByKeyboard.current = false; return; }
    if (drawer === 'agent-settings' && pendingBotActionRef.current) {
      openedByKeyboard.current = false;
      const action = pendingBotActionRef.current;
      pendingBotActionRef.current = null;
      if (action === 'reset') {
        requestAnimationFrame(() => {
          document.querySelector<HTMLElement>('#chat-bot-edit [role="group"][aria-label="Confirm"] button')?.focus();
        });
      }
      return;
    }
    if (drawerElement.contains(document.activeElement)) { openedByKeyboard.current = false; return; }
    // A drawer may name the control that takes focus (try [data-autofocus] without forcing layout first).
    const byKeyboard = openedByKeyboard.current;
    openedByKeyboard.current = false;
    const quietFocus = (el: HTMLElement) => {
      if (byKeyboard) return;
      el.dataset.quietFocus = '';
      const clearQuiet = () => {
        delete el.dataset.quietFocus;
        el.removeEventListener('blur', clearQuiet);
        drawerElement.removeEventListener('keydown', clearQuiet, true);
      };
      el.addEventListener('blur', clearQuiet, {once: true});
      drawerElement.addEventListener('keydown', clearQuiet, {capture: true, once: true});
    };
    let focused = false;
    for (const el of drawerElement.querySelectorAll<HTMLElement>('[data-autofocus]')) {
      if (el.closest('[hidden]')) continue;
      el.focus({preventScroll: true});
      if (document.activeElement === el) { quietFocus(el); focused = true; break; }
    }
    if (!focused) {
      const visible = (el: HTMLElement) => !el.closest('[hidden]') && el.getClientRects().length > 0;
      const focusable = [...drawerElement.querySelectorAll<HTMLElement>('input:not(:disabled):not([type="hidden"]),button.secondary:not(:disabled),select:not(:disabled),textarea:not(:disabled)')].find(visible)
        || [...drawerElement.querySelectorAll<HTMLElement>('button:not(:disabled)')].find(visible);
      if (focusable) { focusable.focus({preventScroll: true}); quietFocus(focusable); }
    }
  }, [drawer]);

  return {drawer, drawerRef, setDrawer, openedByKeyboard, accountPage, setAccountPage, agentSection, setAgentSection, librarySection, setLibrarySection, routineInboxSection, setRoutineInboxSection, tab, setTab, extensionDrawer: extDrawer, open, close, crumbList};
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
