/* Application drawers and full pages: Connections, Account, Shared, Alerts, Add an agent, Activity, Admin/People. */
import {memo, useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode} from 'react';
import {AlertCenter} from '../alert-center';
import type {AccountPage, Bootstrap, PeoplePanelProps, SettingsTabProps} from '../app-types';
import {SharedGallery} from '../inbound-apps';
import {openBeside} from '../panes';
import type {Drawer, Tab} from '../route';
import {SetupBadge} from '../setup-todos';
import {Slot, useSlot} from '../slots';
import {Account} from './account';
import {AgentModal} from './agent-modal';
import {extensionPages, type AgentSection, type ResolvedDrawer, type ResolvedRailTab} from './shell';

const CloseIcon = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true" focusable="false">
    <path d="M18 6 6 18M6 6l12 12"/>
  </svg>
);

function DrawerFrame({id, title, open, wide, page, onClose, label, crumbs, children}: {id: Drawer; title: ReactNode; open: boolean; wide?: boolean;
    page?: boolean; onClose: () => void; label?: string; crumbs?: {group: string; tab?: string}; children: ReactNode}) {
  // A page covers the application and returns to the chat; a drawer slides over it.
  return <section className={'drawer' + (page ? ' page' : wide ? ' wide' : '')} id={id} aria-label={label} hidden={!open}>
    <div className="drawer-head">{page
      ? <nav className="breadcrumb" aria-label="Breadcrumb"><button className="page-back" type="button" data-close aria-label="Back to chat" onClick={onClose}>← Chat</button>
        {crumbs && <><span className="crumb">{crumbs.group}</span><span className="crumb-sep" aria-hidden="true">›</span></>}
        <h2 aria-current={crumbs?.tab ? undefined : 'page'}>{title}</h2>
        {crumbs?.tab && <><span className="crumb-sep" aria-hidden="true">›</span><span className="crumb" aria-current="page">{crumbs.tab}</span></>}</nav>
      : <><h2>{title}</h2><button className="icon close" type="button" data-close aria-label="Close" onClick={onClose}>×</button></>}</div>
    {children}
  </section>;
}

type SettingsDrawerProps = {
  data: Bootstrap;
  csrf: string;
  open: boolean;
  tab: Tab;
  peopleTabs: Tab[];
  peoplePage: boolean;
  shownTabs: Tab[];
  railTabs: ResolvedRailTab[];
  drawers: ResolvedDrawer[];
  settingsNotices: readonly (readonly [string, string])[];
  onSetTab: (tab: Tab) => void;
  onClose: () => void;
};

const SettingsDrawer = memo(function SettingsDrawer({
  data, csrf, open, tab, peopleTabs, peoplePage, shownTabs, railTabs, drawers, settingsNotices, onSetTab, onClose,
}: SettingsDrawerProps) {
  const {shell, notices} = data;
  const settingsTabs = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (!open) return;
    const strip = settingsTabs.current, active = strip?.querySelector<HTMLElement>('.tab.active');
    if (!strip || !active) return;
    const stripBox = strip.getBoundingClientRect(), activeBox = active.getBoundingClientRect();
    if (activeBox.left < stripBox.left) strip.scrollLeft -= stripBox.left - activeBox.left;
    else if (activeBox.right > stripBox.right) strip.scrollLeft += activeBox.right - stripBox.right;
  }, [open, tab]);

  const simplePages = [
    [peopleTabs.length > 0 && !peoplePage, 'people-button', 'People'],
    [peoplePage, 'settings-button', 'Admin'],
    ...railTabs.filter(item => !shownTabs.includes(item.id)).map(item => [true, `${item.id}-button`, item.title]),
    ...drawers.map(item => [true, `${item.id}-button`, item.title]),
    [shell.activity, 'activity-button', 'Activity'],
  ].filter(([allowed]) => allowed);

  return <DrawerFrame id="settings" title={peoplePage ? 'People' : 'Admin'} label={peoplePage ? 'People' : 'Admin'} page
    crumbs={{group: 'Company', tab: peoplePage && tab === 'people' ? undefined : shell.company_tab_labels[tab]}} open={open} onClose={onClose}>
    {shell.admin_assistant && <button className="secondary simple-only" id="simple-admin-assistant" type="button"
      onClick={() => document.getElementById('admin-assistant-entry')?.click()}>Open Admin assistant</button>}
    {simplePages.length > 0 && <nav className="simple-company-pages simple-only" aria-label="Company pages">
      {simplePages.map(([, id, label]) =>
        <button key={String(id)} type="button" className="secondary" onClick={() => document.getElementById(String(id))?.click()}>{label}</button>)}
    </nav>}
    {/* An extension's notice for this drawer (the data of its settings.tab entry). */}
    {settingsNotices.map(([id, text]) => <p key={id} className="notice" id={`${id}-notice`} role="status">{text}</p>)}
    {notices.settings && <p className="muted settings-notice" role="status">{notices.settings}</p>}
    <div className="tabs" role="tablist" ref={settingsTabs}>{shownTabs.map(name => <button key={name} className={'tab' + (name === tab ? ' active' : '')}
      type="button" role="tab" aria-selected={name === tab} aria-controls={`settings-${name}-tab`}
      data-tab={`settings-${name}-tab`} onClick={() => onSetTab(name)}>{shell.company_tab_labels[name]}{name === 'overview' && <SetupBadge/>}</button>)}</div>
    <section id="settings-overview-tab" className="tab-panel" hidden={tab !== 'overview'}><div id="company-overview-view"></div></section>
    {shell.company_tabs.includes('models') && <section id="settings-models-tab" className="tab-panel" hidden={tab !== 'models'}>
      <div className="model-access-help">
        <p>Register multiple models here. Set one company default, then use People › Groups to give members a choice of models for each agent.</p>
        {shell.company_tabs.includes('groups') && <button type="button" className="secondary small-button" onClick={() => onSetTab('groups')}>Set group model choices</button>}
      </div>
      <div id="model-setup-view"></div>
    </section>}
    {shell.company_tabs.includes('voice') && <section id="settings-voice-tab" className="tab-panel" hidden={tab !== 'voice'}><div id="voice-settings-view"></div></section>}
    {shell.company_tabs.includes('connectors') && <section id="settings-connectors-tab" className="tab-panel" hidden={tab !== 'connectors'}><div id="connector-catalog-view"></div></section>}
    {shell.company_tabs.includes('skills') && <section id="settings-skills-tab" className="tab-panel" hidden={tab !== 'skills'}><p><a href="/skills/?scope=company&manage=1" target="_blank" rel="noopener noreferrer">Manage company skills</a></p><div id="company-plugins-view"></div></section>}
    {shell.company_tabs.includes('network') && <section id="settings-network-tab" className="tab-panel" hidden={tab !== 'network'}>
      {notices.network && <p className="muted settings-notice" role="status">{notices.network}</p>}<div id="network-view"></div></section>}
    {/* An extension's Admin tabs (slot settings.tab), each where the shell lists its tab. */}
    {useSlot('settings.tab').filter(entry => shell.company_tabs.includes(entry.id as Tab)).map(entry =>
      <section key={entry.id} id={`settings-${entry.id}-tab`} className="tab-panel" hidden={tab !== entry.id}>
        {entry.render?.({active: open && tab === entry.id, shell} satisfies SettingsTabProps)}</section>)}
    {shell.company_tabs.includes('people') && <section id="settings-people-tab" className="tab-panel" hidden={tab !== 'people'}><div id="company-people-view"></div>
      <Slot name="people.panel" props={{place: 'invitation', account: data.account, csrf} satisfies PeoplePanelProps}/></section>}
    {shell.company_tabs.includes('groups') && <section id="settings-groups-tab" className="tab-panel" hidden={tab !== 'groups'}><div id="company-groups-view"></div></section>}
    {shell.company_tabs.includes('activity') && <section id="settings-activity-tab" className="tab-panel" hidden={tab !== 'activity'}><div id="activity-settings-view"></div></section>}
    {shell.company_tabs.includes('security') && <section id="settings-security-tab" className="tab-panel" hidden={tab !== 'security'}><div id="company-security-view"></div></section>}
  </DrawerFrame>;
});

export type AppDrawersProps = {
  data: Bootstrap;
  csrf: string;
  drawer: Drawer | null;
  tab: Tab;
  accountPage: AccountPage | null;
  agentSection: AgentSection;
  assistantBot: boolean;
  skillUpdates: number;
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
  data, csrf, drawer, tab, accountPage, agentSection, assistantBot, skillUpdates, peopleTabs, peoplePage, shownTabs, railTabs, drawers,
  approvalRoutes, settingsNotices, onSetDrawer, onSetTab, onSetAccountPage, onSetAgentSection, onClose, onUnreadChange,
}: AppDrawersProps) {
  const {shell, member, notices} = data;
  const organization = member?.organization;
  const handleClose = useCallback(() => onClose(true), [onClose]);
  const handleManageComputer = useCallback(() => {
    onClose();
    window.dispatchEvent(new CustomEvent('platform:manage-computer'));
  }, [onClose]);
  const modalScrim = drawer === 'account' || drawer === 'agent-settings' || drawer === 'chat-bots';
  const pageScrim = drawer === 'settings' || drawer === 'apps' || drawer === 'activity' || drawers.some(item => item.id === drawer);
  // An extension's page may be a tab of Connections; the Account row stays.
  const [connectorsTab, setConnectorsTab] = useState<string>('connections');
  const tabPage = extensionPages().find(page => page.tab && member && page.shown(shell));

  const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';
  useEffect(() => {
    if (drawer !== 'agent-settings' && drawer !== 'chat-bots') return;
    const trapTab = (event: KeyboardEvent) => {
      if (event.key !== 'Tab' || event.defaultPrevented) return;
      const container = document.getElementById(drawer);
      if (!container || container.hidden) return;
      // Leave Tab alone when a separate modal dialog (e.g. GoTo, AboutDialog, ConfirmButton modal) is open on top.
      const nestedModal = [...document.querySelectorAll<HTMLElement>('dialog[open], [role="dialog"][aria-modal="true"]:not(.drawer)')]
        .some(el => !el.hidden && el.getClientRects().length > 0);
      if (nestedModal) return;
      const active = document.activeElement;
      // Let portaled dialogs or listboxes (e.g. ConfirmButton modal, ModelSelect menu) handle their own Tab order.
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
    <DrawerFrame id="connectors" title="Connections" open={drawer === 'connectors'} onClose={handleClose}>
      {tabPage?.tab?.({tab: connectorsTab, setTab: setConnectorsTab})}
      {/* The connections view stays mounted: its controller finds it by id and keeps open forms. */}
      <div id="connectors-connections" hidden={tabPage !== undefined && connectorsTab === tabPage.id}>
        {notices.connector && <p className="notice" id="connector-notice" role="status">{notices.connector}</p>}
        {(approvalRoutes || shell.mcp_write_approvals) && <div id="saved-write-approvals-container"/>}
        <div id="connections-view"></div>
      </div>
      {tabPage && connectorsTab === tabPage.id && drawer === 'connectors'
        && <section id={`connectors-${tabPage.id}`} aria-label={tabPage.name}>{tabPage.render?.({csrf})}</section>}
    </DrawerFrame>
    <section className="drawer account-modal" id="account" role="dialog" aria-modal="true" aria-label="Account" hidden={drawer !== 'account'}>
      <button className="icon close account-modal-close" type="button" data-close aria-label="Close" onClick={handleClose}>×</button>
      <Account data={data} csrf={csrf} open={drawer === 'account'} page={accountPage} setPage={onSetAccountPage}/>
    </section>
    {shell.chat && <section className="drawer agent-modal" id="agent-settings" role="dialog" aria-modal="true" aria-labelledby="agent-modal-title" hidden={drawer !== 'agent-settings'} aria-hidden={drawer !== 'agent-settings' || undefined}>
      <button className="icon close agent-modal-close" type="button" data-close aria-label="Close" onClick={handleClose}>×</button>
      <AgentModal open={drawer === 'agent-settings'} section={agentSection} onSetSection={onSetAgentSection}
        assistantBot={assistantBot} assistantBotsEnabled={Boolean(shell.assistant_bots)} skillUpdates={skillUpdates}
        onManageComputer={member ? handleManageComputer : undefined}/>
    </section>}
    {/* The Shared page (owner, 2026-11-10): a card opens beside the chat, so the page closes first. */}
    {member && <DrawerFrame id="apps" title="Shared" label="Shared" page open={drawer === 'apps'} onClose={handleClose}>
      <SharedGallery csrf={csrf} open={drawer === 'apps'} onOpen={pane => { onClose(); openBeside(pane); }}/>
    </DrawerFrame>}
    {shell.alerts && member && <DrawerFrame id="alerts" title="Alerts" open={drawer === 'alerts'} onClose={handleClose}>
      <AlertCenter csrf={csrf} open={drawer === 'alerts'} onUnreadChange={onUnreadChange} onOpenConnections={() => onSetDrawer('connectors')}/>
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
    {shell.activity && <DrawerFrame id="activity" title="Activity" label="Activity" page crumbs={{group: 'Company'}} open={drawer === 'activity'} onClose={handleClose}>
      <div id="activity-view"></div>
    </DrawerFrame>}
    {drawers.map(item => <DrawerFrame key={item.id} id={item.id} title={item.title} label={item.title} page crumbs={{group: 'Company'}} open={drawer === item.id} onClose={handleClose}>
      <p className="muted">{item.intro(organization ?? '')}</p>
      <div id={`${item.id}-view`}></div>
    </DrawerFrame>)}
    {shell.settings && <SettingsDrawer data={data} csrf={csrf} open={drawer === 'settings'} tab={tab}
      peopleTabs={peopleTabs} peoplePage={peoplePage} shownTabs={shownTabs} railTabs={railTabs} drawers={drawers}
      settingsNotices={settingsNotices} onSetTab={onSetTab} onClose={handleClose}/>}
    <div className={'scrim' + (modalScrim ? ' modal-scrim' : '') + (pageScrim ? ' page-scrim' : '')} id="scrim" hidden={!drawer} onClick={handleClose}></div>
  </div>;
});
