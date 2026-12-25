/* Application drawers, modals, and embedded pages: Connections, Account modal, Agent modal, Add an agent modal, Alerts, Shared, Activity, Admin/People. */
import {memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode} from 'react';
import {AlertCenter} from '../alert-center';
import type {AccountPage, Bootstrap} from '../app-types';
import {SharedGallery} from '../inbound-apps';
import {openBeside} from '../panes';
import type {Drawer, Tab} from '../route';
import {SetupBadge} from '../setup-todos';
import {useSlot} from '../slots';
import {Account} from './account';
import {AdminMainPanels} from './admin-panels';
import {AgentModal} from './agent-modal';
import {classifyDrawer} from '../sidebar/model';
import {extensionPages, type AgentSection, type ResolvedDrawer, type ResolvedRailTab} from './shell';

const CloseIcon = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true" focusable="false">
    <path d="M18 6 6 18M6 6l12 12"/>
  </svg>
);

function DrawerFrame({id, title, open, wide, onClose, label, children}: {id: Drawer; title: ReactNode; open: boolean; wide?: boolean;
    onClose: () => void; label?: string; children: ReactNode}) {
  return <section className={'drawer' + (wide ? ' wide' : '')} id={id} aria-label={label} hidden={!open}>
    <div className="drawer-head"><h2>{title}</h2><button className="icon close" type="button" data-close aria-label="Close" onClick={onClose}>×</button></div>
    {children}
  </section>;
}

function EmbeddedPage({id, title, backTarget, backAriaLabel, open, wide, onClose, label, children}: {
  id: Drawer; title: ReactNode; backTarget: string; backAriaLabel: string; open: boolean; wide?: boolean;
  onClose: () => void; label?: string; children: ReactNode;
}) {
  return <section className={'drawer page' + (wide ? ' page-wide' : '')} id={id} aria-label={label} hidden={!open}>
    <div className="page-nav-bar">
      <button className="page-back" type="button" data-close aria-label={backAriaLabel} onClick={onClose}>← {backTarget}</button>
      <h2 className="page-nav-title">{title}</h2>
      <button className="icon close page-close" type="button" data-close aria-label="Close" onClick={onClose}><CloseIcon/></button>
    </div>
    <div className="page-body">{children}</div>
  </section>;
}

function EmbeddedSettingsPage({
  data, csrf, backTarget, backAriaLabel, open, tab, companyTabs, peopleTabs, peoplePage, shownTabs, railTabs, drawers, settingsNotices, onSetTab, onClose,
}: {
  data: Bootstrap;
  csrf: string;
  backTarget: string;
  backAriaLabel: string;
  open: boolean;
  tab: Tab;
  companyTabs: Tab[];
  peopleTabs: Tab[];
  peoplePage: boolean;
  shownTabs: Tab[];
  railTabs: ResolvedRailTab[];
  drawers: ResolvedDrawer[];
  settingsNotices: readonly (readonly [string, string])[];
  onSetTab: (tab: Tab) => void;
  onClose: () => void;
}) {
  const {shell} = data;
  const settingsSlot = useSlot('settings.tab');
  const tabsRef = useRef<HTMLDivElement>(null);
  const mainRef = useRef<HTMLDivElement>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);
  const wasOpenRef = useRef(false);
  const prevTabRef = useRef<Tab>(tab);

  useLayoutEffect(() => {
    if (!open) {
      wasOpenRef.current = false;
      prevTabRef.current = tab;
      return;
    }
    if (mainRef.current && prevTabRef.current !== tab) {
      mainRef.current.scrollTop = 0;
    }
    const strip = tabsRef.current, active = strip?.querySelector<HTMLElement>('.tab.active');
    if (strip && active) {
      const stripBox = strip.getBoundingClientRect(), activeBox = active.getBoundingClientRect();
      if (activeBox.left < stripBox.left) strip.scrollLeft -= stripBox.left - activeBox.left + 8;
      else if (activeBox.right > stripBox.right) strip.scrollLeft += activeBox.right - stripBox.right + 8;
    }
    const activeEl = document.activeElement;
    if (wasOpenRef.current && prevTabRef.current !== tab && activeEl && activeEl instanceof HTMLElement && activeEl.closest('#settings [hidden]')) {
      titleRef.current?.focus({preventScroll: true});
    }
    wasOpenRef.current = true;
    prevTabRef.current = tab;
  }, [open, tab]);

  const onTabKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const keys = ['ArrowRight', 'ArrowLeft', 'Home', 'End'];
    if (!keys.includes(event.key)) return;
    const strip = tabsRef.current;
    if (!strip) return;
    const tabs = [...strip.querySelectorAll<HTMLButtonElement>('[role="tab"]')];
    const current = (event.target as Element | null)?.closest<HTMLButtonElement>('[role="tab"]');
    const idx = current ? tabs.indexOf(current) : -1;
    if (idx === -1 || !tabs.length) return;
    let nextIdx = idx;
    if (event.key === 'Home') nextIdx = 0;
    else if (event.key === 'End') nextIdx = tabs.length - 1;
    else if (event.key === 'ArrowRight') nextIdx = (idx + 1) % tabs.length;
    else if (event.key === 'ArrowLeft') nextIdx = (idx - 1 + tabs.length) % tabs.length;
    event.preventDefault();
    const next = tabs[nextIdx];
    const nextName = next.dataset.tabName as Tab | undefined;
    next.focus();
    if (nextName) onSetTab(nextName);
  };

  const simplePages = useMemo(() => [
    [peopleTabs.length > 0 && !peoplePage, 'people-button', 'People'] as const,
    [peoplePage && companyTabs.some(name => !peopleTabs.includes(name)), 'settings-button', 'Admin'] as const,
    ...railTabs.filter(item => !shownTabs.includes(item.id)).map(item => [true, `${item.id}-button`, item.title] as const),
    ...drawers.map(item => [true, `${item.id}-button`, item.title] as const),
    [Boolean(shell.activity), 'activity-button', 'Activity'] as const,
  ].filter(([allowed]) => allowed), [peopleTabs, peoplePage, companyTabs, railTabs, shownTabs, drawers, shell.activity]);

  return <section className="drawer page" id="settings" aria-label={peoplePage ? 'People' : 'Admin'} hidden={!open}>
    <div className="page-nav-bar">
      <button className="page-back" type="button" data-close aria-label={backAriaLabel} onClick={onClose}>← {backTarget}</button>
      <div className="tabs page-centered-tabs" role="tablist" aria-label={peoplePage ? 'People sections' : 'Admin sections'} ref={tabsRef} onKeyDown={onTabKeyDown}>
        {shownTabs.map(name => {
          const isActive = name === tab;
          return <button key={name} className={'tab' + (isActive ? ' active' : '')} type="button" role="tab"
            id={`admin-tab-${name}`} aria-selected={isActive} aria-controls={`settings-${name}-tab`}
            data-tab={`settings-${name}-tab`} data-tab-name={name}
            tabIndex={isActive ? 0 : -1} data-autofocus={isActive ? '' : undefined}
            onClick={() => onSetTab(name)}>
            <span>{shell.company_tab_labels[name] ?? name}</span>
            {name === 'overview' && <SetupBadge/>}
          </button>;
        })}
      </div>
      <button className="icon close page-close" type="button" data-close aria-label="Close" onClick={onClose}><CloseIcon/></button>
    </div>
    <div className="page-body" ref={mainRef}>
      {(shell.admin_assistant || simplePages.length > 0) && <div className="page-simple-links simple-only">
        {shell.admin_assistant && <button className="secondary" id="simple-admin-assistant" type="button"
          onClick={() => document.getElementById('admin-assistant-entry')?.click()}>Open Admin assistant</button>}
        {simplePages.length > 0 && <nav className="simple-company-pages" aria-label="Company pages">
          {simplePages.map(([, id, label]) =>
            <button key={id} type="button" className="secondary" onClick={() => document.getElementById(id)?.click()}>{label}</button>)}
        </nav>}
      </div>}
      <AdminMainPanels data={data} csrf={csrf} open={open} tab={tab} companyTabs={companyTabs}
        settingsNotices={settingsNotices} settingsSlot={settingsSlot} onSetTab={onSetTab}
        mainRef={mainRef} titleRef={titleRef}/>
    </div>
  </section>;
}

export type AppDrawersProps = {
  data: Bootstrap;
  csrf: string;
  drawer: Drawer | null;
  connectorsOpen?: boolean;
  onCloseConnectors?: () => void;
  tab: Tab;
  accountPage: AccountPage | null;
  agentSection: AgentSection;
  assistantBot: boolean;
  skillUpdates: number;
  backTarget: string;
  backAriaLabel: string;
  companyTabs: Tab[];
  peopleTabs: Tab[];
  peoplePage: boolean;
  shownTabs: Tab[];
  railTabs: ResolvedRailTab[];
  drawers: ResolvedDrawer[];
  approvalRoutes: {list: string; decide: string; forget: string} | null | undefined;
  settingsNotices: readonly (readonly [string, string])[];
  onSetDrawer: (drawer: Drawer | null) => void;
  onSetTab: (tab: Tab) => void;
  onSetAccountPage: (page: AccountPage | null) => void;
  onSetAgentSection: (section: AgentSection) => void;
  onClose: (restoreFocus?: boolean) => void;
  onUnreadChange: (count: number) => void;
};

export const AppDrawers = memo(function AppDrawers({
  data, csrf, drawer, connectorsOpen, onCloseConnectors, tab, accountPage, agentSection, assistantBot, skillUpdates, backTarget, backAriaLabel, companyTabs, peopleTabs, peoplePage,
  shownTabs, railTabs, drawers, approvalRoutes, settingsNotices, onSetDrawer, onSetTab, onSetAccountPage, onSetAgentSection, onClose, onUnreadChange,
}: AppDrawersProps) {
  const {shell, member, notices} = data;
  const organization = member?.organization;
  const handleClose = useCallback(() => onClose(true), [onClose]);
  const isConnectorsOpen = Boolean(connectorsOpen ?? drawer === 'connectors');
  const handleCloseConnectors = useCallback(() => {
    if (onCloseConnectors) onCloseConnectors();
    else handleClose();
  }, [onCloseConnectors, handleClose]);
  const handleScrimClick = useCallback(() => {
    if (isConnectorsOpen) handleCloseConnectors();
    else handleClose();
  }, [isConnectorsOpen, handleCloseConnectors, handleClose]);
  const handleManageComputer = useCallback(() => {
    onClose();
    window.dispatchEvent(new CustomEvent('platform:manage-computer'));
  }, [onClose]);
  const drawerIds = useMemo(() => drawers.map(item => item.id), [drawers]);
  const drawerClass = classifyDrawer(drawer, drawerIds);
  const isEmbeddedPage = drawerClass === 'embedded-page';
  const modalScrim = drawerClass === 'modal';
  // An extension's page may be a tab of Connections; the Account row stays.
  const [connectorsTab, setConnectorsTab] = useState<string>('connections');
  const [adminOpened, setAdminOpened] = useState(drawer === 'settings');
  if (drawer === 'settings' && !adminOpened) setAdminOpened(true);
  const tabPage = extensionPages().find(page => page.tab && member && page.shown(shell));
  const onOpenAppPane = useCallback((pane: Parameters<typeof openBeside>[0]) => { onClose(); openBeside(pane); }, [onClose]);
  const onOpenConnections = useCallback(() => onSetDrawer('connectors'), [onSetDrawer]);

  const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';
  useEffect(() => {
    if (!drawer || (drawer !== 'agent-settings' && drawer !== 'chat-bots')) return;
    const trapTab = (event: globalThis.KeyboardEvent) => {
      if (event.key !== 'Tab' || event.defaultPrevented) return;
      const container = document.getElementById(drawer);
      if (!container || container.hidden) return;
      // Leave Tab alone when a separate modal dialog (e.g. GoTo, AboutDialog, ConfirmButton modal) is open on top.
      if (document.querySelector('.confirm-backdrop, #account-menu')) return;
      const nestedModal = [...document.querySelectorAll<HTMLElement>('dialog[open], [role="dialog"][aria-modal="true"]:not(.drawer)')]
        .some(el => !el.hidden && el.getClientRects().length > 0);
      if (nestedModal) return;
      const active = document.activeElement;
      if (active && active !== document.body && !container.contains(active)) return;
      const inClosedDetails = (el: HTMLElement) => {
        let details = el.parentElement?.closest('details');
        while (details && container.contains(details)) {
          if (!details.open && !(el.tagName === 'SUMMARY' && el.parentElement === details)) return true;
          details = details.parentElement?.closest('details');
        }
        return false;
      };
      const focusable = [...container.querySelectorAll<HTMLElement>(FOCUSABLE)]
        .filter(el => !el.closest('[hidden]') && !inClosedDetails(el) && el.getClientRects().length > 0 && el.tabIndex >= 0);
      if (!focusable.length) return;
      const first = focusable[0], last = focusable[focusable.length - 1];
      if (event.shiftKey && (active === first || active === container || active === document.body)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && (active === last || active === document.body)) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener('keydown', trapTab);
    return () => document.removeEventListener('keydown', trapTab);
  }, [drawer]);
  return <div id="drawers">
    <DrawerFrame id="connectors" title="Connections" open={isConnectorsOpen} onClose={handleCloseConnectors}>
      {tabPage?.tab?.({tab: connectorsTab, setTab: setConnectorsTab})}
      {/* The connections view stays mounted: its controller finds it by id and keeps open forms. */}
      <div id="connectors-connections" hidden={tabPage !== undefined && connectorsTab === tabPage.id}>
        {notices.connector && <p className="notice" id="connector-notice" role="status">{notices.connector}</p>}
        {(approvalRoutes || shell.mcp_write_approvals) && <div id="saved-write-approvals-container"/>}
        <div id="connections-view"></div>
      </div>
      {tabPage && connectorsTab === tabPage.id && isConnectorsOpen
        && <section id={`connectors-${tabPage.id}`} aria-label={tabPage.name}>{tabPage.render?.({csrf})}</section>}
    </DrawerFrame>
    <section className="drawer account-modal" id="account" role="dialog" aria-modal="true" aria-label="Account" hidden={drawer !== 'account'}>
      <button className="icon close account-modal-close" type="button" data-close aria-label="Close" onClick={handleClose}><CloseIcon/></button>
      <Account data={data} csrf={csrf} open={drawer === 'account'} page={accountPage} setPage={onSetAccountPage}/>
    </section>
    {shell.chat && <section className="drawer agent-modal" id="agent-settings" role="dialog" aria-modal="true" aria-labelledby="agent-modal-title" hidden={drawer !== 'agent-settings'} aria-hidden={drawer !== 'agent-settings' || undefined}>
      <button className="icon close agent-modal-close" type="button" data-close aria-label="Close" onClick={handleClose}><CloseIcon/></button>
      <AgentModal open={drawer === 'agent-settings'} section={agentSection} onSetSection={onSetAgentSection}
        assistantBot={assistantBot} assistantBotsEnabled={Boolean(shell.assistant_bots)} skillUpdates={skillUpdates}
        onManageComputer={member ? handleManageComputer : undefined}/>
    </section>}
    {/* The Shared page (owner, 2026-11-10): a card opens beside the chat, so the page closes first. */}
    {member && <EmbeddedPage id="apps" title="Shared" backTarget={backTarget} backAriaLabel={backAriaLabel} label="Shared" open={drawer === 'apps'} onClose={handleClose}>
      <SharedGallery csrf={csrf} open={drawer === 'apps'} onOpen={onOpenAppPane}/>
    </EmbeddedPage>}
    {shell.alerts && member && <DrawerFrame id="alerts" title="Alerts" open={drawer === 'alerts'} onClose={handleClose}>
      <AlertCenter csrf={csrf} open={drawer === 'alerts'} onUnreadChange={onUnreadChange} onOpenConnections={onOpenConnections}/>
    </DrawerFrame>}
    {shell.chat && <section className="drawer create-agent-modal" id="chat-bots" role="dialog" aria-modal="true" aria-labelledby="chat-bots-title" hidden={drawer !== 'chat-bots'} aria-hidden={drawer !== 'chat-bots' || undefined}>
      <button className="icon close create-agent-modal-close" type="button" data-close aria-label="Close" onClick={handleClose}><CloseIcon/></button>
      <div className="create-agent-head">
        <h2 id="chat-bots-title">Add an agent</h2>
        <p className="muted small create-agent-sub">Pick a ready-made template or define your own instructions, model, and icon.</p>
      </div>
      <div id="bot-editor"></div>
      <p className="muted small create-agent-foot-note">Each agent has its own instructions, conversations, files and routines. Your agents share your cloud computer and its browser, so a site you or any agent is signed into is available to your other agents; give each agent only the connections it needs. An agent shared with you runs on your computer with your accounts; only its owner can change it.</p>
    </section>}
    {shell.activity && <EmbeddedPage id="activity" title="Activity" backTarget={backTarget} backAriaLabel={backAriaLabel} label="Activity" wide open={drawer === 'activity'} onClose={handleClose}>
      <div id="activity-view"></div>
    </EmbeddedPage>}
    {drawers.map(item => <EmbeddedPage key={item.id} id={item.id} title={item.title} backTarget={backTarget} backAriaLabel={backAriaLabel} label={item.title} wide open={drawer === item.id} onClose={handleClose}>
      <p className="muted">{item.intro(organization ?? '')}</p>
      <div id={`${item.id}-view`}></div>
    </EmbeddedPage>)}
    {shell.settings && (adminOpened
      ? <EmbeddedSettingsPage data={data} csrf={csrf} backTarget={backTarget} backAriaLabel={backAriaLabel} open={drawer === 'settings'} tab={tab}
          companyTabs={companyTabs} peopleTabs={peopleTabs} peoplePage={peoplePage} shownTabs={shownTabs}
          railTabs={railTabs} drawers={drawers} settingsNotices={settingsNotices} onSetTab={onSetTab} onClose={handleClose}/>
      : <section className="drawer page" id="settings" aria-label={peoplePage ? 'People' : 'Admin'} hidden/>)}
    <div className={'scrim' + (modalScrim ? ' modal-scrim' : '')} id="scrim" hidden={!((drawer && !isEmbeddedPage) || isConnectorsOpen)} onClick={handleScrimClick}></div>
  </div>;
});
