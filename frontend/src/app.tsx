/* The standalone application (ADR 0084 standalone entry, step 3b).
 *
 * It renders the page layout the removed template home page rendered (step 4b
 * removed it), with the same element ids and classes, so home.css, the chat and desktop controllers and
 * every existing island work unchanged. Drawers, tabs, the side panel and the
 * expanded screen are React state synced with the hash route. The bootstrap is
 * display data; every action keeps its existing server authorization. */
import {useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState} from 'react';
import {createRoot, type Root} from 'react-dom/client';
import {AboutDialog} from './about';
import {AccountMenu} from './account-menu';
import {renewAlerts, resolveAlert} from './alerts';
import {Announcements} from './announcements';
import type {AccountPage, Bootstrap, ShellStart} from './app-types';
import {initBotOrder} from './bot-order';
import {ComputerChip} from './computer-chip';
import {PhoneTabs, TopBar} from './console-frame';
import {setFeatures} from './features';
import {initFilesPreferences} from './files-preferences';
import {interfaceMode, useSimpleMode} from './interface-mode';
import {FINE_HOVER_QUERY, useMediaQuery, useMenuFolds, usePhone} from './media-queries';
import {openBeside, Panes, usePanes} from './panes';
import {classifyDrawer, resolveBackTarget} from './sidebar/model';
import {dispatchSidebar, useSidebarView} from './sidebar/store';
import {type RailView} from './sidebar/model';
import {parseRoute} from './route';
import {ToastStack} from './toast-stack';
import {requestServiceProbe, subscribeServiceHealth} from './service-health';
// docs/editions.md (amendment of 2026-11-26): an extension adds its pages, tabs, rows and text through the slots.
import {offerSlots, useSlot} from './slots';
import {reachPage, StatusPills} from './status-pills';
import {setTimeZone} from './time';
import {UpdateNotices} from './update-notice';
import {applyAppearance, fontStyle, textSize} from './app/appearance';
import {ChatStage} from './app/chat-stage';
import {useActivityView, useChatCommands, useMountControllers} from './app/controllers';
import {AppDrawers} from './app/drawers';
import {NavigationRail} from './app/rail';
import {extensionPages, isNonBotView, PEOPLE_TABS, resolveShellCaps, useBodyClass, useIsAssistantBot, type AgentSection, type Options, type PanelState} from './app/shell';
import {readSavedPanelWidth, SidePanel} from './app/side-panel';
import {buildCompanyPages, useAssistantPanel, useDrawerNavigation, usePanelEvents, useShellPolicies} from './app/use-shell-sync';

export type {AccountIdentityProps, AccountPageEntry, AccountPageProps, ApprovalListData, Bootstrap, MovedSection,
  PeoplePanelProps, SettingsTabData, SettingsTabProps, ShellDrawer, ShellRail, ShellStart} from './app-types';

function App({data, options}: {data: Bootstrap; options: Options}) {
  const simple = useSimpleMode();
  const {shell, member, snapshots} = data;
  const csrf = options.csrf;
  useShellPolicies(data);
  const initial = parseRoute(location.hash);
  // ADR 0178: the panes beside the chat, carried in the route.
  const panes = usePanes();
  // ADR 0188 amendment (2026-10-21): whether Files asks before Move to Trash.
  useState(() => initFilesPreferences(member?.appearance?.confirm_trash, member?.appearance?.files_preferences_url, csrf));
  // The member's own order of their bot list.
  useState(() => initBotOrder(member?.appearance?.bot_order, member?.appearance?.bot_order_url, csrf));

  const caps = resolveShellCaps(data);
  const {commandPages, drawers, rails, approvalRoutes, settingsNotices, companyTabs, companyTab, railTabs, peopleTabs} = caps;
  const [panel, setPanel] = useState<PanelState>('');
  const [panelWidth, setPanelWidth] = useState<number | null>(() => readSavedPanelWidth());
  const [simplePanelOpen, setSimplePanelOpen] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [alertUnread, setAlertUnread] = useState(0);
  const [serviceUnavailable, setServiceUnavailable] = useState(false);
  // Manage computer (status, network, maintenance) is a closed section under the panel's screen.
  const [manageOpen, setManageOpen] = useState(false);
  const opener = useRef<Element | null>(null);
  const pendingBotActionRef = useRef<string | null>(null);
  const desktop = shell.desktop;
  const canOpenDesktop = desktop.provisioned && desktop.configured && !desktop.locked_down;
  const filesAvailable = Boolean(member && shell.chat && desktop.configured && !desktop.locked_down);
  const phone = usePhone();
  // A link with a Files pane opens the rail on the Files tree, on a wide screen.
  useState(() => { if (filesAvailable && initial.panes.includes('files') && !initial.popout && !phone) dispatchSidebar({type: 'SELECT_VIEW', view: 'files'}); });
  const chosenView = useSidebarView();
  useEffect(() => subscribeServiceHealth(setServiceUnavailable), []);

  const nav = useDrawerNavigation({data, initial, caps, opener, pendingBotActionRef, setExpanded});
  const {drawer, drawerRef, setDrawer, openedByKeyboard, accountPage, setAccountPage, agentSection, setAgentSection, tab, setTab, open, close, toggleDrawer, crumbList} = nav;
  // Connections is an independent right-side drawer: opening it highlights its button
  // without closing Admin/embedded pages or deselecting other sidebar resources.
  const [connectorsOpen, setConnectorsOpen] = useState(() => initial.drawer === 'connectors' || Boolean(data.notices.connector));
  const connectorsOpenRef = useRef(connectorsOpen);
  connectorsOpenRef.current = connectorsOpen;
  const connectorsOpenerRef = useRef<Element | null>(null);
  const drawerIds = useMemo(() => drawers.map(item => item.id), [drawers]);
  const drawerIdsRef = useRef(drawerIds);
  drawerIdsRef.current = drawerIds;
  const closeConnectors = useCallback((restoreFocus = false) => {
    const prevOpener = connectorsOpenerRef.current;
    connectorsOpenerRef.current = null;
    setConnectorsOpen(false);
    if (drawerRef.current === 'connectors') {
      close(restoreFocus);
      return;
    }
    if (restoreFocus) {
      const target = (prevOpener instanceof HTMLElement && prevOpener !== document.body && prevOpener.isConnected && prevOpener.getClientRects().length
        ? prevOpener : document.getElementById('plugins-button'));
      if (target instanceof HTMLElement) {
        target.dataset.quietTooltip = '';
        try { target.focus({preventScroll: true}); }
        finally { delete target.dataset.quietTooltip; }
      }
    }
  }, [close, drawerRef]);
  const toggleConnectors = useCallback(() => {
    if (connectorsOpenRef.current) { closeConnectors(true); return; }
    const active = document.activeElement;
    connectorsOpenerRef.current = active && active !== document.body ? active : document.getElementById('plugins-button');
    setConnectorsOpen(true);
  }, [closeConnectors]);
  const prevDrawerRef = useRef(drawer);
  useEffect(() => {
    const prev = prevDrawerRef.current;
    prevDrawerRef.current = drawer;
    if (drawer === 'connectors') {
      setConnectorsOpen(true);
    } else if (prev === 'connectors' || (drawer && classifyDrawer(drawer, drawerIdsRef.current) === 'overlay-drawer')) {
      setConnectorsOpen(false);
    }
  }, [drawer]);
  useEffect(() => {
    const onEscape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented || !connectorsOpen) return;
      if (document.querySelector('dialog[open], .confirm-backdrop, #account-menu')) return;
      const currentDrawer = drawerRef.current;
      if (currentDrawer && currentDrawer !== 'connectors' && classifyDrawer(currentDrawer, drawerIdsRef.current) !== 'embedded-page') return;
      const menu = (event.target as Element | null)?.closest?.('#connectors details[open]');
      if (menu) {
        event.preventDefault();
        menu.removeAttribute('open');
        menu.querySelector<HTMLElement>('summary')?.focus();
        return;
      }
      event.preventDefault();
      closeConnectors(true);
    };
    document.addEventListener('keydown', onEscape);
    return () => document.removeEventListener('keydown', onEscape);
  }, [connectorsOpen, closeConnectors, drawerRef]);
  useActivityView(drawer);
  useMountControllers({data, options, canOpenDesktop, drawers, rails, drawer, connectorsOpen, tab, onSetTab: setTab, onOpen: open, onSetExpanded: setExpanded});

  const organization = member?.organization;
  const peoplePage = peopleTabs.includes(tab);
  const name = member?.display_name || data.account.email;
  const menuFolds = useMenuFolds(phone);
  const railView: RailView = chosenView === 'files' && !filesAvailable || chosenView === 'rooms' && !shell.rooms ? 'bots' : chosenView;
  const filesRail = railView === 'files' && !phone && !panes.popout;
  const drawerClass = classifyDrawer(drawer, drawerIds);
  const embeddedPage = drawerClass === 'embedded-page';
  const activeDestination = drawerClass === 'embedded-page' || drawerClass === 'overlay-drawer';
  const splitPanes = Boolean(panes.shown.length && shell.chat && !panes.popout && !filesRail);
  useLayoutEffect(() => {
    dispatchSidebar({type: 'SYNC_CONTEXT', context: {splitPanes, embeddedPage, activeDestination, phone}});
  }, [splitPanes, embeddedPage, activeDestination, phone]);
  const openFiles = useCallback(() => {
    setDrawer(null);
    if (phone || panes.popout) { openBeside({kind: 'files'}); return; }
    dispatchSidebar({type: 'SELECT_VIEW', view: 'files', openPanel: menuFolds});
    // The Files view keeps the rail beside split panes, so the rail leaves its sheet.
    if (document.getElementById('navigation-rail')?.parentElement?.id === 'mobile-navigation') document.getElementById('close-navigation')?.click();
  }, [setDrawer, phone, panes.popout, menuFolds]);
  // The owner (2026-11-03): without a display name the account shows the email's name part; the email is in its menu.
  const emailName = data.account.email.split('@')[0] || data.account.email;
  const shownName = member?.display_name && member.display_name.trim().toLowerCase() !== data.account.email.trim().toLowerCase()
    ? member.display_name : emailName;
  const assistantsOn = Boolean(shell.admin_assistant || rails.length);
  const {assistantOpen, assistantView, setAssistantView} = useAssistantPanel(simple, phone, setSimplePanelOpen, setPanel);
  const assistantBot = useIsAssistantBot(Boolean(shell.assistant_bots));
  const [computerPulse, setComputerPulse] = useState(0);
  const desktopInPane = Boolean(shell.chat && !panes.popout && panes.shown.some(pane => pane.kind === 'desktop'));
  const wasDesktopInPane = useRef(desktopInPane);
  useEffect(() => {
    const entered = desktopInPane && !wasDesktopInPane.current;
    wasDesktopInPane.current = desktopInPane;
    if (entered) {
      if (simple) setSimplePanelOpen(false);
      else setPanel(prev => (prev === 'panel-shown' ? '' : prev));
    }
  }, [desktopInPane, simple]);
  // Owner request 2026-10-23: the top bar computer chip opens the Computer panel, as /computer does.
  const openComputer = useCallback((pulse = false) => {
    setDrawer(null);
    if (!desktopInPane || !pulse) {
      if (simple) setSimplePanelOpen(true);
      else setPanel('panel-shown');
    }
    if (pulse) setComputerPulse(count => count + 1);
    requestAnimationFrame(() => document.getElementById(desktopInPane && pulse ? 'screen' : 'computer')?.scrollIntoView({block: 'nearest'}));
  }, [setDrawer, desktopInPane, simple]);
  const openAgentSettings = useCallback((section: AgentSection = 'edit', nextOpener?: Element | null) => {
    if (!shell.chat) {
      if (simple) setSimplePanelOpen(true);
      else setPanel('panel-shown');
      return;
    }
    if (isNonBotView()) return;
    const cur = nextOpener ?? document.activeElement;
    if (cur && cur !== document.body && !document.getElementById('agent-settings')?.contains(cur)) {
      opener.current = cur;
      openedByKeyboard.current = Boolean(cur instanceof HTMLElement && cur.matches(':focus-visible'));
    } else if (drawerRef.current !== 'agent-settings') {
      openedByKeyboard.current = false;
    }
    setAgentSection(section);
    setDrawer('agent-settings');
  }, [shell.chat, simple]);
  const toggleAgentSettings = useCallback((nextOpener?: Element | null) => {
    if (drawerRef.current === 'agent-settings') { close(true); return; }
    openAgentSettings('edit', nextOpener);
  }, [close, openAgentSettings]);
  const handleShowPanel = useCallback(() => {
    if (simple) setSimplePanelOpen(true);
    else setPanel('panel-shown');
  }, [simple]);
  const handleHidePanel = useCallback(() => {
    if (simple) setSimplePanelOpen(false);
    else setPanel('panel-hidden');
  }, [simple]);
  const skillUpdates = usePanelEvents({chatEnabled: shell.chat, drawerRef, opener, openedByKeyboard, pendingBotActionRef, setAgentSection, setDrawer, setManageOpen, openComputer});
  useChatCommands({shell, member, simple, phone, menuFolds, filesAvailable, commandPages, opener, openFiles, openComputer, crumbList, setAccountPage, setDrawer});

  // Rooms and assistants hide the computer chip; opening Activity/People/Admin keeps it visible.
  const roomOpen = useBodyClass('room-open');
  const extensionAssistantOpen = useBodyClass('extension-assistant-open');
  useEffect(() => {
    if ((roomOpen || assistantOpen || extensionAssistantOpen) && drawer === 'agent-settings') {
      setDrawer(null);
    }
  }, [roomOpen, assistantOpen, extensionAssistantOpen, drawer]);
  const showComputerFallback = Boolean(member && !filesAvailable && !roomOpen && !assistantOpen && !extensionAssistantOpen);
  const showComputer = filesAvailable || showComputerFallback;
  const fallbackComputerTitle = desktop.locked_down ? 'Cloud computer unavailable'
    : !desktop.configured ? 'Cloud computer not set up' : 'Cloud computer';
  const computerChip = useMemo(() => filesAvailable
    ? <ComputerChip csrf={csrf} onOpen={() => openComputer(canOpenDesktop)}/>
    : showComputerFallback
      ? <span className="computer-chip-place">
          <button type="button" id="computer-open" className="computer-chip computer-chip-open"
            title={fallbackComputerTitle} aria-label="Show cloud computer" onClick={() => openComputer(false)}>
            <span className="computer-chip-icon" aria-hidden="true">
              <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" focusable="false">
                <rect x="1.25" y="2.25" width="13.5" height="9" rx="1.5"/><path d="M8 11.25v2.5M5 14h6"/></svg>
            </span>
            <span className="computer-chip-text" aria-hidden="true">Computer</span>
          </button>
        </span>
      : null, [filesAvailable, csrf, openComputer, canOpenDesktop, showComputerFallback, fallbackComputerTitle]);
  // Owner, 2026-11-14: with a mouse the strip stays beside split panes, so split panes keep
  // the float and drop the top bar too; a touch screen, whose rail is a sheet, and a popped-out pane keep both.
  const fineHover = useMediaQuery(FINE_HOVER_QUERY);
  const splitApp = Boolean(panes.shown.length && shell.chat && !panes.popout);
  const splitTopBar = !!(panes.shown.length && shell.chat) && (!!panes.popout || !fineHover);
  const popout = Boolean(panes.popout && shell.chat);
  useLayoutEffect(() => {
    const root = document.documentElement;
    root.toggleAttribute('data-split-app', splitApp);
    root.toggleAttribute('data-split-top-bar', splitTopBar);
    root.toggleAttribute('data-chat-disabled', !shell.chat);
    root.toggleAttribute('data-popout', popout);
  }, [splitApp, splitTopBar, shell.chat, popout]);
  useLayoutEffect(() => () => {
    const root = document.documentElement;
    root.removeAttribute('data-split-app');
    root.removeAttribute('data-split-top-bar');
    root.removeAttribute('data-chat-disabled');
    root.removeAttribute('data-popout');
  }, []);
  const activeRailTab = drawer === 'settings' && railTabs.some(item => item.id === tab) ? tab : null;
  const shownTabs = useMemo(() => {
    if (peoplePage) return peopleTabs;
    const admin = companyTabs.filter(name => !PEOPLE_TABS.includes(name));
    return admin.length > 0 ? admin : companyTabs;
  }, [peoplePage, peopleTabs, companyTabs]);
  const overModal = drawer === 'settings' && phone;
  const headerControls = phone || roomOpen || assistantOpen || splitTopBar;
  const onOpenStatusPill = useCallback((kind: Parameters<typeof reachPage>[0] | 'app') => {
    if (kind === 'app') open('apps');
    else { open('account'); setAccountPage(reachPage(kind)); }
  }, [open, setAccountPage]);
  const statusPills = useMemo(() => <StatusPills onOpen={onOpenStatusPill}/>, [onOpenStatusPill]);
  const appStyle = useMemo(() => (panes.shown.length && shell.chat) || panelWidth ? {
    ...(panes.shown.length && shell.chat ? {['--pane-columns' as string]: panes.paneColumns} : {}),
    ...(panelWidth ? {['--panel-w' as string]: `${panelWidth}px`} : {}),
  } : undefined, [panes.shown.length, shell.chat, panes.paneColumns, panelWidth]);
  const paneChoices = useMemo(() => ({activity: Boolean(shell.activity), files: filesAvailable, desktop: Boolean(member && desktop.configured && !desktop.locked_down), member: Boolean(member),
    rooms: ((snapshots.rooms as {rooms?: {id: string; name: string; joined?: boolean}[]} | undefined)?.rooms || []).filter(room => room.joined).map(room => ({id: room.id, name: room.name}))}),
    [shell.activity, filesAvailable, member, desktop.configured, desktop.locked_down, snapshots.rooms]);

  const companyPages = useMemo(() => buildCompanyPages(shell, companyTabs, railTabs, setTab, open), [shell, companyTabs, railTabs, setTab, open]);
  const handleAbout = useCallback(() => {
    const active = document.activeElement;
    opener.current = active && active !== document.body ? active : null;
    setAccountPage('help');
    setDrawer('account');
  }, []);
  const handleOpenAccount = useCallback((page: AccountPage | null) => {
    if (!page) { open('account'); return; }
    opener.current = document.getElementById('account-button');
    setAccountPage(page);
    setDrawer('account');
  }, [open]);
  const accountMenuPages = useMemo(() => extensionPages().filter(page => page.menu).map(page => ({id: page.id, name: page.name})), []);
  const accountMenu = useMemo(() => <AccountMenu name={shownName} email={data.account.email} logoutUrl={data.account.logout_url} privacyUrl={data.account.privacy_url} csrf={csrf}
    pages={accountMenuPages} onOpen={handleOpenAccount}/>, [shownName, data.account.email, data.account.logout_url, data.account.privacy_url, csrf, accountMenuPages, handleOpenAccount]);
  const handleAlerts = useCallback(() => open('alerts'), [open]);
  const handleActivity = useCallback(() => open('activity'), [open]);
  const phoneAccount = useMemo(() => ({name, csrf, logoutUrl: data.account.logout_url,
    // The role text already names Activity viewer when the member holds it.
    detail: [organization, member?.role, shell.activity && !/activity viewer/i.test(member?.role || '') && 'Activity viewer'].filter(Boolean).join(' · ') || data.account.email}),
    [name, csrf, data.account.logout_url, organization, member?.role, shell.activity, data.account.email]);
  const backTarget = resolveBackTarget({roomOpen, filesRail});
  return <>
    {serviceUnavailable && <div id="service-disconnected" className="service-disconnected" role="alert">
      <strong>Server connection lost.</strong>
      <span>Chat, approvals, and computer controls are unavailable. Trying to reconnect…</span>
      <button type="button" className="secondary" onClick={requestServiceProbe}>Retry now</button>
    </div>}
    {member && data.announcements && <Announcements key={data.announcements.context} config={data.announcements} csrf={options.csrf}/>}
    <UpdateNotices/>
    <TopBar onAbout={member ? handleAbout : undefined} organization={organization} logoUrl={member?.logo_url} lost={serviceUnavailable} rooms={Boolean(shell.rooms)}
      computer={showComputer && (phone || !shell.chat) ? computerChip : undefined}
      companyPages={companyPages}
      overModal={overModal}
      account={accountMenu}/>
    <div className={'app' + (simple ? simplePanelOpen ? ' panel-shown' : ' panel-hidden' : panel ? ' ' + panel : '') + (!shell.chat ? ' chat-disabled' : '') + (panes.shown.length && shell.chat ? ' split' : '') + (desktopInPane ? ' desktop-in-pane' : '') + (splitTopBar ? ' split-top-bar' : '') + (panes.popout && shell.chat ? ' popout' : '') + (filesRail ? ' files-view' : '')} id="app"
      style={appStyle}>
      <NavigationRail shell={shell} member={member} csrf={csrf} simple={simple} phone={phone} popout={Boolean(panes.popout)} menuFolds={menuFolds}
        railView={railView} filesAvailable={filesAvailable} filesRail={filesRail}
        roomOpen={roomOpen} assistantOpen={assistantOpen} drawer={drawer === 'agent-settings' ? null : drawer}
        connectorsOpen={connectorsOpen} onToggleConnectors={toggleConnectors} activeRailTab={activeRailTab}
        companyTabs={companyTabs} companyTab={companyTab} peopleTabs={peopleTabs} peoplePage={peoplePage}
        railTabs={railTabs} drawers={drawers} rails={rails} alertUnread={alertUnread}
        onOpen={open} onToggleDrawer={toggleDrawer} onClose={close} onSetTab={setTab} onOpenFiles={openFiles}/>
      <ChatStage shell={shell} member={member} organization={organization} phone={phone} simple={simple}
        agentSettingsOpen={drawer === 'agent-settings'} drawerOpen={Boolean(drawer)} roomOpen={roomOpen} assistantOpen={assistantOpen}
        extensionAssistantOpen={extensionAssistantOpen}
        headerControls={headerControls} showComputer={showComputer} computerChip={computerChip}
        skillUpdates={skillUpdates}
        statusPills={statusPills} approvalRoutes={approvalRoutes} rails={rails}
        onShowPanel={handleShowPanel}
        onOpenAgentSettings={openAgentSettings} onToggleAgentSettings={toggleAgentSettings}/>
      {shell.chat && <Panes state={panes} csrf={csrf} choices={paneChoices}/>}
      <SidePanel data={data} csrf={csrf}
        panelWidth={panelWidth} onResizePanel={setPanelWidth} expanded={expanded} onSetExpanded={setExpanded}
        computerPulse={computerPulse}
        manageOpen={manageOpen} onSetManageOpen={setManageOpen} assistantsOn={assistantsOn}
        assistantOpen={assistantOpen} assistantView={assistantView} onSetAssistantView={setAssistantView}
        roomOpen={roomOpen} extensionAssistantOpen={extensionAssistantOpen}
        onHidePanel={handleHidePanel}/>
      <AppDrawers data={data} csrf={csrf} drawer={drawer} tab={tab} accountPage={accountPage}
        connectorsOpen={connectorsOpen} onCloseConnectors={closeConnectors}
        agentSection={agentSection} assistantBot={assistantBot} skillUpdates={skillUpdates} backTarget={backTarget.label} backAriaLabel={backTarget.ariaLabel}
        companyTabs={companyTabs} peopleTabs={peopleTabs} peoplePage={peoplePage} shownTabs={shownTabs}
        railTabs={railTabs} drawers={drawers} approvalRoutes={approvalRoutes} settingsNotices={settingsNotices}
        onSetDrawer={setDrawer} onSetTab={setTab} onSetAccountPage={setAccountPage} onSetAgentSection={setAgentSection}
        onClose={close} onUnreadChange={setAlertUnread}/>
      <dialog id="mobile-navigation" aria-label="Navigation"></dialog>
    </div>
    <PhoneTabs alerts={Boolean(shell.alerts && member)} unread={alertUnread} onAlerts={handleAlerts}
      activity={Boolean(shell.activity)} onActivity={handleActivity}
      account={phoneAccount}/>
    <AboutDialog about={data.about}/>
    <ToastStack/>
    <div id="session-recovery-view"></div>
    <div id="session-warning-view"></div>
  </>;
}

const LOADING_RAIL_ROWS: readonly [string, string][] = [
  ['62%', '84%'],
  ['48%', '74%'],
  ['58%', '68%'],
  ['42%', '78%'],
];

function WorkspaceLoading() {
  return <div className="workspace-loading" role="status" aria-live="polite">
    <span className="visually-hidden">Loading your workspace…</span>
    <aside className="workspace-loading-rail" aria-hidden="true">
      <div className="workspace-loading-strip">
        <span className="skel-bar workspace-loading-mark"/>
        <span className="skel-bar workspace-loading-icon"/>
        <span className="skel-bar workspace-loading-icon"/>
        <span className="skel-bar workspace-loading-icon"/>
      </div>
      <div className="workspace-loading-list">
        <div className="workspace-loading-head">
          <span className="skel-bar" style={{width: '52%'}}/>
        </div>
        <div className="workspace-loading-search">
          <span className="skel-bar sm" style={{width: '44%'}}/>
        </div>
        <div className="workspace-loading-items">
          {LOADING_RAIL_ROWS.map(([titleW, subW], i) => <div key={i} className="workspace-loading-item">
            <span className="skel-bar workspace-loading-avatar"/>
            <div className="workspace-loading-lines">
              <span className="skel-bar" style={{width: titleW}}/>
              <span className="skel-bar sm" style={{width: subW}}/>
            </div>
          </div>)}
        </div>
        <div className="workspace-loading-foot">
          <span className="skel-bar workspace-loading-avatar sm"/>
          <span className="skel-bar sm" style={{width: '56%'}}/>
        </div>
      </div>
    </aside>
    <main className="workspace-loading-stage" aria-hidden="true">
      <div className="workspace-loading-center">
        <span className="workspace-spinner"/>
      </div>
      <div className="workspace-loading-composer">
        <span className="skel-bar sm" style={{width: '32%'}}/>
      </div>
    </main>
  </div>;
}

export function startApp(container: HTMLElement, options: Options) {
  const host = container as HTMLElement & {__dezkRoot?: Root};
  host.__dezkRoot?.unmount();
  const root: Root = createRoot(container);
  host.__dezkRoot = root;
  async function load(initial = false) {
    if (!initial || !container.querySelector('.workspace-loading')) {
      root.render(<WorkspaceLoading/>);
    }
    let response: Response;
    try { response = await fetch(options.bootstrap, {credentials: 'same-origin', cache: 'no-store', headers: {Accept: 'application/json'}}); }
    catch (_) { return failed(); }
    if (response.status === 401) {
      const body = await response.json().catch(() => ({}));
      location.assign(typeof body.login_url === 'string' && /^\/(?![/\\])/.test(body.login_url) ? body.login_url : options.loginUrl);
      return;
    }
    if (!response.ok) return failed();
    let data: Bootstrap;
    try { data = await response.json(); } catch (_) { return failed(); }
    if (data?.schema !== 1) return failed();
    applyAppearance(data.member?.appearance?.theme || 'dark',
      textSize(data.member?.appearance?.text_size), fontStyle(data.member?.appearance?.font), interfaceMode(data.member?.appearance?.interface_mode));
    setTimeZone(data.member?.timezone);
    // An alert link opens the destination resolved for this member, including
    // full bot alert content in the Alerts drawer.
    if (new URLSearchParams(location.search).has('alert')) {
      const route = await resolveAlert(location.search);
      const rest = new URLSearchParams(location.search);
      rest.delete('alert');
      const query = rest.toString() ? '?' + rest.toString() : '';
      history.replaceState(null, '', location.pathname + query + (route ? '#' + route : location.hash));
    }
    if (data.shell.alerts) void renewAlerts(options.csrf).catch(() => {});
    // Before any component reads a route, so none reads a route of a group the edition does not offer.
    setFeatures(data.shell.features);
    offerSlots(data.shell.extensions?.offered);
    for (const entry of useSlot('shell.start')) (entry.data as ShellStart)(data);
    root.render(<App data={data} options={options}/>);
  }
  function failed() {
    root.render(<div className="login-card auth-card" role="alert"><p>Your workspace could not be loaded.</p>
      <button type="button" onClick={() => void load()}>Try again</button></div>);
  }
  void load(true);
}
