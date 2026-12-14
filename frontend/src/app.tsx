/* The standalone application (ADR 0084 standalone entry, step 3b).
 *
 * It renders the page layout the removed template home page rendered (step 4b
 * removed it), with the same element ids and classes, so home.css, the chat and desktop controllers and
 * every existing island work unchanged. Drawers, tabs, the side panel and the
 * expanded screen are React state synced with the hash route. The bootstrap is
 * display data; every action keeps its existing server authorization. */
import {NavGlyph, NavIcon, type NavIconDrawn, type NavIconName} from './nav-icons';
import {FINE_HOVER_QUERY, useMediaQuery, useMenuFolds, usePhone} from './media-queries';
import {createPortal} from 'react-dom';
import {createRoot, type Root} from 'react-dom/client';
import {Fragment, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore, type ReactNode} from 'react';
import {startChat} from './chat-controller';
import {GETTING_STARTED_GREETING, GETTING_STARTED_TOPICS, isGettingStarted} from './bot-presets';
import {startDesktop} from './desktop-controller';
import {formatRoute, parseRoute, TABS, type Drawer, type Tab} from './route';
import {readActivity, openBeside, Panes, usePanes} from './panes';
import type {PaneSpec} from './pane-spec';
import type {Proposal} from './approval-card';
import {setFeatures} from './features';
import {CloudComputer, LOCKED_DESKTOP} from './computers';
// docs/editions.md (amendment of 2026-11-26): an extension adds its pages, tabs, rows and text through the slots.
import {offerSlots, Slot, slotText, useSlot, type Offered, type SlotEntry} from './slots';
import {SharedGallery} from './inbound-apps';
import {closeRailList, railFolded, railToggleTip, setRailCollapsed, setRailFlyout, setRailSplit, setRailView, useRailFlyout, useRailFolded, useRailSection, useRailView, type RailView} from './rail-sections';
import {RailFiles} from './workspace-files';
import {mountConnections} from './connections';
import {ComposerLine} from './composer-line';
import {NewChatButton} from './composer';
import {mountModelsPage} from './model-setup';
import {mountCompany} from './company';
import {mountAssistantShell} from './admin-assistant';
import {mountAssistantBots} from './assistant-bots';
import {PANEL_EVENT, type PanelDetail, type PanelView} from './assistant-about';
import {mountSecurity, type SecurityOverview} from './security';
import {mountConnectorCatalog} from './connector-catalog';
import {mountCompanyPlugins} from './company-plugins';
import {mountNetwork} from './network';
import {mountGroups} from './groups';
import {mountRoomShell} from './rooms';
import {mountSessionRecovery} from './auth';
import {wireMobileNavigation} from './navigation';
import {renewAlerts, resolveAlert} from './alerts';
import {AlertCenter} from './alert-center';
import {AlertSettings} from './alert-settings';
import {requestServiceProbe, subscribeServiceHealth} from './service-health';
import {UpdateNotices} from './update-notice';
import {reachPage, StatusPills} from './status-pills';
import {setTimeZone} from './time';
import {PhoneTabs, TopBar} from './console-frame';
import {ComputerChip} from './computer-chip';
import {AccountMenu} from './account-menu';
import {ConnectionNotice} from './chat-notices';
import {PastConversations} from './past-conversations';
import {AgentPill} from './agent-pill';
import {AgentApps, SharedApps} from './bots';
import {ModelPill, NO_WORKING_MODEL, OPEN_MODEL_PICKER} from './model-pill';
import {CommandRefused, setCommandHandler} from './chat-commands';
import {ActivityNoticeSection, mountActivitySettings, type ActivityNotice} from './activity-settings';
import {ReadAloudSettings, readAloudSupported, setReadAloudCompany, type BrowserVoices} from './read-aloud';
import {mountVoiceSettings} from './voice-settings';
import {DictationSettings, dictationSupported, setDictation, setWakeWordPolicy} from './dictation';
import {setStreamingDictation} from './speech-stream';
import {mountActivityView} from './activity-view';
import {RunStrip} from './run-strip';
import {applyInterfaceMode, interfaceMode, useSimpleMode, type InterfaceMode} from './interface-mode';
import {initFilesPreferences, saveAskBeforeTrash, useFilesPreferences} from './files-preferences';
import {initBotOrder} from './bot-order';
import {AboutDialog, openAbout, type About} from './about';
import {ConversationTitle} from './conversation-title';
import {Announcements, type AnnouncementConfig} from './announcements';
import {checkQuery, searchConversations, SearchRefused} from './conversation-search';
import {watchChatStatus} from './chat-status';
import {loadSetup, SetupBadge} from './setup-todos';
import {mountSessionWarning} from './session-warning';
import {setPagesAllowed} from './page-preview';
import {startComputerAfterSignIn} from './computer-state';
import {rememberSignIn, type SignInMethod} from './last-sign-in';

/* docs/editions.md (amendment of 2026-11-26): the slots of the app shell (slots.tsx). The open edition has no entry, so each
 * slot shows nothing. An entry shows only when the server offers its identifier, and then only when its `shown`
 * test accepts this member's shell data. This is display packaging; the server guards each route and action. */
type Shell = Bootstrap['shell'];
type View = {clear?: () => void};
/** `shell.drawer`: a Company page with its rail button, its drawer and its view (#ID-button, #ID, #ID-view). */
export type ShellDrawer = {title: string; intro: (organization: string) => string; glyph: NavIconName | NavIconDrawn;
  shown: (shell: Shell) => boolean; mount: (container: HTMLElement, shell: Shell) => View; onOpen?: () => void};
/** `shell.start`: the data of an entry is a function that takes the bootstrap once, before the page first renders. An
 * extension records there a value of the bootstrap that its modules read later. */
export type ShellStart = (data: Bootstrap) => void;
/** `shell.rail`: a built-in assistant with its rail list (#ID-rail) and its main column (#ID-main). */
export type ShellRail = {shown: (shell: Shell) => boolean; mount: (targets: {rail: HTMLElement; main: HTMLElement}) => View};
/** `settings.tab`: the panel of the Admin tab ID, when the shell lists that tab. */
export type SettingsTabProps = {active: boolean; shell: Shell};
/** The optional data of a `settings.tab` entry: a notice that the Admin drawer shows above its tabs, or none. With `rail`,
 * the tab is a Company page with its own rail button (#ID-button) after People; Admin does not count it as its own. */
export type SettingsTabData = {notice?: (data: Bootstrap) => string | null | undefined; rail?: {title: string; glyph: NavIconName | NavIconDrawn}};
/** The optional data of an `approval.card` entry: the routes of the extension's own approval list, or none, and the
 * body of a decision of its proposal (else {nonce, revision, approved, remember}). */
export type ApprovalListData = {routes?: (shell: Shell) => {list: string; decide: string; forget: string} | null | undefined;
  decision?: (proposal: Proposal, approved: boolean, remember: boolean) => unknown};
/** `account.page`: an Account page ID with its row name and the old section names that open it, after Notifications.
 * `tab` also makes it a tab of the Connections drawer. `keep` holds its content while it is closed. `menu` adds it to the
 * account menu. `command` adds a chat command that opens it. `drawers` are old drawer names that open it. Other entries
 * give a row value (`value`), a part of the identity block, or the new places of old sections (`moved`). */
export type AccountPageEntry = {name: string; sections: string[]; shown: (shell: Shell) => boolean;
  tab?: (props: {tab: string; setTab: (tab: string) => void}) => ReactNode; keep?: 'always' | 'opened'; menu?: boolean;
  command?: {name: string; summary: string; after: string; refused: string}; drawers?: string[]}
  | {value: AccountPage} | {place: 'identity'} | {moved: Record<string, MovedSection>};
/** The new place of a section that left Account: Manage computer of the panel, or a tab of the People page. */
export type MovedSection = {manage: true} | {drawer: 'settings'; tab: Tab};
/** What an `account.page` entry with the place `identity` receives: it renders under the name in the identity block. */
export type AccountIdentityProps = {csrf: string; account: Bootstrap['account']; member: Bootstrap['member']};
/** The props of the `account.page` and `people.panel` entries. Under the People tab a `people.panel` entry gets the place
 * invitation; the person details of company.tsx give the other places (PeoplePanel), so each entry shows at one place. */
export type AccountPageProps = {csrf: string; open?: boolean};
export type PeoplePanelProps = {place: 'invitation'; account: Bootstrap['account']; csrf: string};
/** `account.help`: an entry with an order of 100 or more shows after About Dezk, the others before What's new. */
const HELP_AFTER_ABOUT = 100;

const drawersOf = (shell: Shell) => useSlot('shell.drawer').filter(entry => (entry.data as ShellDrawer).shown(shell))
  .map(entry => ({id: entry.id as Drawer, ...entry.data as ShellDrawer}));
const railsOf = (shell: Shell) => useSlot('shell.rail').filter(entry => (entry.data as ShellRail).shown(shell))
  .map(entry => ({id: entry.id, ...entry.data as ShellRail}));
type ExtensionPage = {id: string; render: SlotEntry['render']} & Extract<AccountPageEntry, {name: string}>;
const extensionPages = (): ExtensionPage[] => useSlot('account.page').filter(entry => 'name' in (entry.data as AccountPageEntry))
  .map(entry => ({id: entry.id, ...entry.data as Extract<AccountPageEntry, {name: string}>, render: entry.render}));
/** The extension's Account page that an old drawer name of a link opens, or none. */
const pageOfOldDrawer = (name: Drawer | null) => name ? extensionPages().find(page => page.drawers?.includes(name)) ?? null : null;
/** The Admin tabs of an extension that are Company pages with their own rail button (SettingsTabData). */
const railTabsOf = (tabs: Tab[]) => useSlot('settings.tab').filter(entry => tabs.includes(entry.id) && (entry.data as SettingsTabData | undefined)?.rail)
  .map(entry => ({id: entry.id as Tab, ...(entry.data as SettingsTabData).rail!}));

export type Bootstrap = {
  announcements?: AnnouncementConfig;
  schema: 1;
  bundle: string;
  member: {computer_setup?: {size: string; setup_url: string | null}; display_name: string; role: string; organization: string; timezone: string; logo_url?: string;
    appearance: {theme: Theme; layout?: string; url: string;
      text_size?: TextSize; font?: FontStyle; interface_mode?: InterfaceMode;
      confirm_trash?: boolean; files_preferences_url?: string; bot_order?: string[]; bot_order_url?: string;
      template_skills_done?: string[]; template_skills_url?: string;
      getting_started_due?: boolean; getting_started_url?: string}} | null;
  account: {email: string; sign_in_method?: SignInMethod | null; memberships: {id: string; organization: string; role: string; selected: boolean}[];
    privacy_url?: string | null; logout_url: string;
    vm_recovery_url: string | null; announcements_url?: string | null};
  // The About box; absent from an older server, when every value reads "Not recorded".
  about?: About;
  // True once, on the first page after an interactive sign-in.
  start_computer?: boolean;
  shell: {
    // docs/editions.md: the feature groups of extensions that this edition offers; absent from an older server.
    features?: Record<string, boolean>;
    // docs/editions.md (amendment of 2026-11-26): the slot entries that the server offers (slots.tsx); absent from an older server.
    extensions?: {offered: Offered};
    chat: boolean;
    alerts?: boolean;
    desktop: {configured: boolean; renewable: boolean; locked_down: boolean; provisioned: boolean; state: string;
      resources?: {profile: string; memory_mib: number; vcpus: number; disk_mib: number} | null};
    // ADR 0224: whether the company lets the chat run a bot's interactive page.
    pages?: boolean; page_publishing?: boolean; file_sharing?: boolean;
    rooms?: boolean; admin_assistant?: boolean; assistant_bots?: boolean;
    settings: boolean; company_tabs: Tab[]; company_tab_labels: Record<string, string>; company_tab: Tab; models_task: string;
    models_current_label: string; models_review_label?: string; model_selection_available: boolean | null;
    model_selection_detail?: ModelSelectionDetail | null;
    mcp_write_approvals?: {list: string; decide: string; forget: string; mark_read: string} | null;
    // ADR 0178: what activity viewers see of this member; null without an active company.
    activity_notice?: ActivityNotice | null;
    // ADR 0178: the member holds the Activity viewer role.
    activity?: boolean;
    // ADR 0305: the browser voices that read-aloud may use; absent from an older server.
    voice?: {browser_voices: BrowserVoices; dictation?: boolean; provider_voice?: boolean;
      voice_name?: string; voice_choices?: string[]; wake_word?: boolean; streaming_dictation?: boolean};
  };
  // docs/editions.md (amendment of 2026-11-26): a web extension adds its own entries to the account, shell and notices parts
  // (tenancy.bootstrap_view.extended); only its modules read them.
  notices: {connector: string | null; settings: string | null; network: string | null; connector_result: unknown; rooms?: string | null};
  snapshots: Record<string, any>;
};

type Options = {bootstrap: string; loginUrl: string; csrf: string};

/* The saved model selection's "Technical details", as the template page draws them (step 4a). */
type ModelSelectionDetail = {default: true; text: string; revision: number | null}
  | {default: false; revision: number; transport: string; selected_at: string; selected_by: string};

function ModelSelectionDetails({detail}: {detail: ModelSelectionDetail}) {
  return <details><summary>Technical details</summary>{detail.default
    ? <><p className="eyebrow">CURRENT SELECTION</p><p className="muted" id="model-selection-default">{detail.text}</p></>
    : <><p className="eyebrow">CURRENT SELECTION · REVISION {detail.revision}</p><table className="audit-table"><tbody>
      <tr><th>Transport</th><td>{detail.transport}</td></tr>
      <tr><th>Selected</th><td>{detail.selected_at} by {detail.selected_by}</td></tr></tbody></table></>}
  </details>;
}

// The closed text sizes (percent of the browser text size) and font styles the server accepts.
const TEXT_SIZES = [90, 100, 110, 125, 140] as const;
type TextSize = typeof TEXT_SIZES[number];
const FONT_STYLES = [['condensed', 'Condensed'], ['standard', 'Standard'], ['system', 'System']] as const;
type FontStyle = typeof FONT_STYLES[number][0];
// ADR 0178: the closed colour schemes the server accepts, with the name a member sees and the scheme background.
const THEMES = [['graphite', 'Graphite', '#0e1013'], ['daylight', 'Daylight', '#eceff2'], ['paper', 'Paper', '#ece6da'],
  ['sage', 'Sage', '#e6ebe6'], ['dusk', 'Dusk', '#1f2227'], ['contrast', 'High Contrast', '#000000']] as const;
type Theme = typeof THEMES[number][0];
const TEXT_DEFAULTS = {text_size: 100 as TextSize, font: 'condensed' as FontStyle};
const textSize = (value: unknown): TextSize => TEXT_SIZES.includes(value as TextSize) ? value as TextSize : TEXT_DEFAULTS.text_size;
const fontStyle = (value: unknown): FontStyle => FONT_STYLES.some(([key]) => key === value) ? value as FontStyle : TEXT_DEFAULTS.font;

function applyAppearance(theme: string, size: TextSize = TEXT_DEFAULTS.text_size, font: FontStyle = TEXT_DEFAULTS.font, mode: InterfaceMode = 'full') {
  applyInterfaceMode(mode);
  document.documentElement.dataset.theme = theme;
  document.documentElement.dataset.textSize = String(size);
  document.documentElement.dataset.font = font;
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content',
    THEMES.find(([key]) => key === theme)?.[2] || '#0e1013');
}

/* docs/editions.md: the open starting questions need only the web and the member's files. An extension gives its
 * own question in the place of each one, as the `text` entries `chat.starter-N` and `chat.starter-N.prompt`. */
const STARTERS: [string, string][] = [
  ['A web page to summarize', 'Read the web page that I give you and summarize it with source citations.'],
  ['A file to review', 'Find a recent file in my Files that I should review, read it, and summarize it with source citations.'],
  ['Plan my week', 'Help me plan my week. Ask what I must get done, then make a to-do list with the most important items first.'],
];
const starters = (): [string, string][] => STARTERS.map(([label, prompt], index) =>
  [slotText(`chat.starter-${index + 1}`, label), slotText(`chat.starter-${index + 1}.prompt`, prompt)]);

type ListedBots = {bots: {id: string; name: string; icon?: string | null; kind?: string}[]; current: string | null};
function useListedBots() {
  const [listed, setListed] = useState<ListedBots>(() => (window as Window & {__platformBots?: ListedBots}).__platformBots || {bots: [], current: null});
  useEffect(() => {
    const changed = (event: Event) => setListed((event as CustomEvent<ListedBots>).detail);
    window.addEventListener('platform-bots', changed);
    return () => window.removeEventListener('platform-bots', changed);
  }, []);
  return listed;
}
/* An empty conversation offers starting questions. Getting Started greets the member and
 * offers Dezk topics instead; a chip puts its question in the message box (the click handler is on the section). */
function ChatStarters() {
  const listed = useListedBots();
  const guide = isGettingStarted(listed.bots.find(bot => bot.id === listed.current));
  return <section id="chat-starters" className={'chat-starters' + (guide ? ' chat-greeting' : '')} aria-labelledby="chat-starters-title">
    {guide && <p className="chat-greeting-text">{GETTING_STARTED_GREETING}</p>}
    <h3 id="chat-starters-title">{guide ? 'Topics' : 'Try a starting question'}</h3>
    <div>{(guide ? GETTING_STARTED_TOPICS : starters()).map(([label, prompt]) =>
      <button key={label} className="chip" type="button" data-prompt={prompt}>{label}</button>)}</div></section>;
}

const PEOPLE_TABS: string[] = ['people', 'groups'];
/* The Admin tab to show when leaving the People page: the company's default unless it is a People tab. */
function shownAdminTab(tabs: string[], fallback: string) {
  return !PEOPLE_TABS.includes(fallback) ? fallback : tabs.find(name => !PEOPLE_TABS.includes(name)) || fallback;
}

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

/* ADR 0178 amendment 2026-10-20: the Account pane is an identity block and five rows.
 * Each row opens its own page inside the drawer; the page title takes focus, and the back
 * control or Escape returns to the list. The route's `section` names the open page, so a link
 * to an old section opens the page that now holds it. */
// An extension's pages (slot account.page) follow Notifications.
type AccountPage = 'appearance' | 'notifications' | 'read-aloud' | 'privacy' | 'help' | (string & {});
const accountPages = (): [AccountPage, string][] => [['appearance', 'Appearance'], ['notifications', 'Notifications'],
  // ADR 0305: dictation and read-aloud choices; the page id stays read-aloud for old links.
  ['read-aloud', 'Voice'],
  ...extensionPages().map(page => [page.id, page.name] as [AccountPage, string]),
  ['privacy', 'Privacy'], ['help', 'Help and about']];
// The old section names and element ids, each mapped to the page that holds its item now. An `account.help` entry
// names the old sections of its part of the Help page (`sections`).
const accountSections = (): Record<string, AccountPage> => ({
  'appearance': 'appearance', 'preferences': 'appearance', 'timezone': 'appearance', 'account-timezone': 'appearance',
  'notifications': 'notifications', 'alerts': 'notifications', 'alerts-settings': 'notifications',
  ...Object.fromEntries(extensionPages().flatMap(page => page.sections.map(section => [section, page.id]))),
  'privacy': 'privacy', 'activity': 'privacy', 'account-activity-notice': 'privacy',
  'help': 'help', 'about': 'help', 'account-about': 'help', 'updates': 'help', 'whats-new': 'help',
  ...Object.fromEntries(useSlot('account.help').flatMap(entry => ((entry.data as {sections?: string[]} | undefined)?.sections ?? [])
    .map(section => [section, 'help' as AccountPage])))});
const accountPageOf = (section: string | null | undefined): AccountPage | null => section && accountSections()[section] || null;
/* The old sections that left Account: they open the Shared page, or the new place that an extension names for its own
 * old sections (an `account.page` entry with `moved`). */
function movedAccountSection(section: string | null | undefined): {drawer: 'apps'} | MovedSection | null {
  if (section === 'published-apps' || section === 'account-published-apps') return {drawer: 'apps'};
  if (!section) return null;
  for (const entry of useSlot('account.page')) {
    const moved = (entry.data as {moved?: Record<string, MovedSection>}).moved?.[section];
    if (moved) return moved;
  }
  return null;
}
// The row value names the text size in words (the owner's example: "Graphite · Medium").
const TEXT_SIZE_WORDS: Record<TextSize, string> = {90: 'Small', 100: 'Medium', 110: 'Large', 125: 'Larger', 140: 'Largest'};
type SavedAppearance = {theme: Theme; text_size: TextSize};

function Account({data, csrf, page, setPage}: {data: Bootstrap; csrf: string; page: AccountPage | null; setPage: (page: AccountPage | null) => void}) {
  const {account, member} = data;
  // The extension's pages that this page view opened: a page with `keep` opened holds its content from then on.
  const [opened, setOpened] = useState<string[]>(page ? [page] : []);
  const [look, setLook] = useState<SavedAppearance | null>(member
    ? {theme: member.appearance.theme, text_size: textSize(member.appearance.text_size)} : null);
  const name = member?.display_name || account.email;
  const sameName = name.trim().toLocaleLowerCase() === account.email.trim().toLocaleLowerCase();
  const version = data.about?.build?.version;
  const pages = extensionPages(), pageNames = accountPages();
  // ADR 0305 slice 2: the company voice reads replies on any browser; otherwise the browser voices need speech synthesis.
  const reads = Boolean(member && data.shell.voice && (data.shell.voice.provider_voice
    || (readAloudSupported() && data.shell.voice.browser_voices !== 'off')));
  const dictates = Boolean(member && data.shell.voice?.dictation && dictationSupported());
  const shown: Record<string, boolean> = {appearance: Boolean(member), notifications: Boolean(data.shell.alerts && member),
    'read-aloud': Boolean(reads || dictates),
    ...Object.fromEntries(pages.map(page => [page.id, Boolean(member && page.shown(data.shell) && page.name)])),
    privacy: Boolean(member), help: true};
  const values: Record<string, ReactNode> = {
    appearance: look && `${THEMES.find(([key]) => key === look.theme)?.[1] || 'Graphite'} · ${TEXT_SIZE_WORDS[look.text_size]}`,
    notifications: null, 'read-aloud': null, privacy: null, help: version && `Version ${version}`};
  // An extension's row value of a page (slot account.page).
  for (const entry of useSlot('account.page')) {
    const row = (entry.data as AccountPageEntry);
    if ('value' in row && shown[row.value]) values[row.value] = entry.render?.({csrf});
  }
  const help = useSlot('account.help');
  const identityParts = useSlot('account.page').filter(entry => (entry.data as {place?: string}).place === 'identity');
  const current = page && shown[page] ? page : null;
  const previous = useRef<AccountPage | null>(current);
  useEffect(() => { if (current && !opened.includes(current)) setOpened([...opened, current]); }, [current]);
  // The page title takes focus when a page opens; back puts focus on the row that opened it.
  useEffect(() => {
    const was = previous.current; previous.current = current;
    if (was === current || document.getElementById('account')?.hidden) return;
    document.getElementById(current ? `account-page-${current}-title` : `account-row-${was}`)?.focus();
  }, [current]);
  const back = () => setPage(null);
  const pageFrame = (key: AccountPage, children: ReactNode) => {
    const title = pageNames.find(([item]) => item === key)![1];
    return shown[key] && <section className="account-page" id={`account-page-${key}`} hidden={current !== key} aria-labelledby={`account-page-${key}-title`}>
      <div className="account-page-head"><button type="button" className="account-back" aria-label="Back to Account" onClick={back}><span aria-hidden="true">‹</span> Account</button>
        <h3 id={`account-page-${key}-title`} tabIndex={-1} data-autofocus={current === key ? '' : undefined}>{title}</h3></div>
      {children}
    </section>;
  };
  return <div className="account-pane" onKeyDown={event => {
    // Escape on a page returns to the list; an open menu inside the page closes first.
    if (event.key !== 'Escape' || !current || (event.target as Element).closest?.('details[open]')) return;
    event.preventDefault(); back();
  }}>
    <div className="account-list" hidden={current !== null}>
      {account.announcements_url && <a className="account-row" href={account.announcements_url}>Manage company announcements</a>}
      <div className="account-identity">
        <div className="account-who"><div className="account-who-text"><strong id="account-name">{name}</strong>
          {!sameName && <span className="account-who-email">{account.email}</span>}
          <span className="muted small">{member ? `${member.organization} · ${member.role}` : 'No active company'}</span></div>
          <form method="post" action={account.logout_url} className="signout"><input type="hidden" name="csrfmiddlewaretoken" value={csrf}/><button className="secondary" type="submit">Sign out</button></form></div>
        {identityParts.map(entry => <Fragment key={entry.id}>{entry.render?.({csrf, account, member} satisfies AccountIdentityProps)}</Fragment>)}
      </div>
      <ul className="account-rows" aria-label="Account settings">
        {pageNames.filter(([key]) => shown[key]).map(([key, label], index) =>
          <li key={key}><button type="button" className="account-row" id={`account-row-${key}`} data-autofocus={current === null && index === 0 ? '' : undefined}
            onClick={() => setPage(key)}><span className="account-row-label">{label}</span>
            {values[key] && <span className="account-row-value">{values[key]}</span>}<span className="account-row-go" aria-hidden="true">›</span></button></li>)}
      </ul>
    </div>
    {pageFrame('appearance', <>
      <p className="muted small" id="account-timezone">Time zone: <strong>{member?.timezone || 'not yet reported'}</strong> · taken from this browser when chat connects; the agent's clock and your reminders use it.</p>
      {member && <Appearance appearance={member.appearance} csrf={csrf} onSaved={saved => setLook({theme: saved.theme, text_size: saved.text_size})}/>}
    </>)}
    {pageFrame('notifications', data.shell.alerts && member && <AlertSettings csrf={csrf}/>)}
    {pageFrame('read-aloud', member && <>{dictates && <DictationSettings/>}
      {reads && <>{dictates && <h4 id="read-aloud-settings-title">Read aloud</h4>}<ReadAloudSettings/></>}</>)}
    {pages.map(page => <Fragment key={page.id}>{pageFrame(page.id, page.keep === 'opened' ? opened.includes(page.id) && page.render?.({csrf, open: current === page.id})
      : member && (page.keep === 'always' || current === page.id) && page.render?.({csrf, open: current === page.id}))}</Fragment>)}
    {pageFrame('privacy', member && <>
      <section className="account-section" aria-label="Your data">
        <p>Your company decides which services and model providers Dezk uses, and it controls the data it holds in Dezk.</p>
        <p>Your company sets how long conversations are kept. To ask for your data to be deleted, contact your company administrator.</p>
        {account.privacy_url && <p><a href={account.privacy_url} target="_blank" rel="noopener">Read the privacy policy</a></p>}
      </section>
      {data.shell.activity_notice && <ActivityNoticeSection notice={data.shell.activity_notice}/>}
    </>)}
    {pageFrame('help', <>
      {member && help.filter(entry => (entry.order ?? 0) < HELP_AFTER_ABOUT).map(entry => <Fragment key={entry.id}>{entry.render?.({})}</Fragment>)}
      {member && <a className="account-action" href="/updates/?client=standalone"><span><strong>What's new</strong><small>Recent changes to agents, computers, and administration.</small></span><span aria-hidden="true">→</span></a>}
      <button type="button" className="account-action" id="account-about" onClick={openAbout}><span><strong>About Dezk</strong><small>Version, build, your company, and details to copy for support.</small></span><span aria-hidden="true">→</span></button>
      {member && help.filter(entry => (entry.order ?? 0) >= HELP_AFTER_ABOUT).map(entry => <Fragment key={entry.id}>{entry.render?.({})}</Fragment>)}
    </>)}
  </div>;
}

function Appearance({appearance, csrf, onSaved}: {appearance: NonNullable<Bootstrap['member']>['appearance']; csrf: string;
    onSaved?: (saved: {theme: Theme; text_size: TextSize}) => void}) {
  const initial = {theme: appearance.theme, text_size: textSize(appearance.text_size), font: fontStyle(appearance.font),
    interface_mode: interfaceMode(appearance.interface_mode)};
  const [saved, setSaved] = useState(initial);
  const [draft, setDraft] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const changed = (Object.keys(draft) as (keyof typeof draft)[]).some(key => draft[key] !== saved[key]);
  const step = TEXT_SIZES.indexOf(draft.text_size);
  const textIsDefault = draft.text_size === TEXT_DEFAULTS.text_size && draft.font === TEXT_DEFAULTS.font;
  async function save() {
    if (busy || !changed) return;
    setBusy(true); setMessage('');
    try {
      const response = await fetch(appearance.url, {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
        // Owner, 2026-11-03: one wide layout; the server still expects the layout key, so the page sends it.
        body: JSON.stringify({...draft, layout: 'workspace'})});
      if (!response.ok) throw new Error('save failed');
      applyAppearance(draft.theme, draft.text_size, draft.font, draft.interface_mode);
      setSaved(draft);
      onSaved?.(draft);
      setMessage('Appearance saved.');
    } catch (_) { setMessage('Appearance could not be saved. Try again.'); }
    finally { setBusy(false); }
  }
  function resetText() {
    setDraft({...draft, ...TEXT_DEFAULTS});
    setMessage('Text size and font style are back to the defaults in the preview. Save to keep them.');
  }
  return <section className="appearance-settings" aria-labelledby="account-page-appearance-title">
    <div className="appearance-save-row">
      <button className="appearance-save" type="button" disabled={busy || !changed} onClick={() => void save()}>Save appearance</button>
    </div>
    <p className="muted small">Preview a choice, then save it for this company account across devices.</p>
    <fieldset disabled={busy}><legend>Interface</legend><div className="appearance-options">
      {(['simple', 'full'] as const).map(mode => <button key={mode} type="button" className="secondary" aria-pressed={draft.interface_mode === mode}
        onClick={() => setDraft({...draft, interface_mode: mode})}>{mode === 'simple' ? 'Simple' : 'Full'}</button>)}
    </div><p className="muted small">Simple keeps conversations and common actions in view. Full shows advanced controls. Permissions stay the same.</p></fieldset>
    <fieldset disabled={busy}><legend>Colors</legend><div className="appearance-options">
      {THEMES.map(([theme, label]) => <button key={theme} type="button" className="secondary" aria-pressed={draft.theme === theme}
        onClick={() => setDraft({...draft, theme})}>{label}</button>)}
    </div></fieldset>
    <div className={`appearance-preview ${draft.theme}`} aria-label="Appearance preview">
      <span className="preview-rail"><i/><i/><i/></span><span className="preview-chat"><i/><i/><i/></span><span className="preview-panel"><i/></span>
    </div>
    {/* Text size and font style; the preview shows the choice before it is saved. */}
    <fieldset disabled={busy}><legend id="text-size-label">Text size</legend><div className="text-size-control" role="group" aria-labelledby="text-size-label">
      <button type="button" className="secondary" aria-label="Smaller text" disabled={step <= 0}
        onClick={() => setDraft({...draft, text_size: TEXT_SIZES[step - 1]})}>A−</button>
      <output id="text-size-value" aria-live="polite">{draft.text_size}%</output>
      <button type="button" className="secondary" aria-label="Larger text" disabled={step >= TEXT_SIZES.length - 1}
        onClick={() => setDraft({...draft, text_size: TEXT_SIZES[step + 1]})}>A+</button>
    </div></fieldset>
    <fieldset disabled={busy}><legend>Font style</legend><div className="appearance-options">
      {FONT_STYLES.map(([font, label]) => <button key={font} type="button" className="secondary" data-font-choice={font} aria-pressed={draft.font === font}
        onClick={() => setDraft({...draft, font})}>{label}</button>)}
    </div></fieldset>
    <div className="text-preview" aria-label="Text preview" data-font-choice={draft.font}
      style={{fontSize: `${(0.875 * draft.text_size / saved.text_size).toFixed(4)}rem`}}>
      <p><strong>Assistant</strong> · The report is ready. I read three files and cited each one.</p>
      <p className="muted">Code keeps its font: <code>workspace/plan.md</code></p>
    </div>
    <button className="secondary" type="button" disabled={busy || textIsDefault} onClick={resetText}>Reset text to defaults</button>
    <p className="muted small" role="status">{message}</p>
    <FilesPreference/>
  </section>;
}

/* ADR 0188 amendment (owner, 2026-10-21): turns the Move to Trash question back on, or off.
 * It saves at once; Delete for ever and Empty trash always ask. */
function FilesPreference() {
  const prefs = useFilesPreferences();
  const [message, setMessage] = useState('');
  if (!prefs.url) return null;
  return <fieldset className="files-preference"><legend>Files</legend>
    <label className="files-preference-choice"><input type="checkbox" checked={prefs.ask} onChange={event => {
      const ask = event.target.checked;
      setMessage('');
      void saveAskBeforeTrash(ask).then(saved => setMessage(saved ? (ask ? 'Files will ask before moving items to Trash.' : 'Files will move items to Trash without asking.')
        : 'Your choice could not be saved. Try again.'));
    }}/><span>Ask before moving files to Trash</span></label>
    <p className="muted small">Trash keeps items until you delete them for ever, and Undo is available. Delete for ever always asks.</p>
    {/* An output, so the page's own "Appearance saved." line stays the one status paragraph. */}
    <output className="muted small files-preference-message">{message}</output>
  </fieldset>;
}

/* The strip and the menu draw from one icon set. */
const StripIcon = ({name}: {name: RailView}) => <NavIcon name={name}/>;

/* ADR 0178 (product owner design E, 2026-10-19): the strip at the far left of the rail switches
 * it between the bots, the rooms and the Files tree; its last button shows or hides the menu.
 * A phone has no strip: More › Files opens the tree full screen. */
/* Whether the body carries a class another controller sets (a room page), read live. */
function useBodyClass(name: string) {
  return useSyncExternalStore(listener => {
    const observer = new MutationObserver(listener);
    observer.observe(document.body, {attributes: true, attributeFilter: ['class']});
    return () => observer.disconnect();
  }, () => document.body.classList.contains(name), () => false);
}

function RailStrip({view, rooms, files, filesCurrent, mainActive, onOpenFiles, splitFold, folds, menuCollapsed}: {
  view: RailView; rooms: boolean; files: boolean; filesCurrent: boolean; mainActive: 'bots' | 'rooms' | null; onOpenFiles: () => void; splitFold: boolean; folds: boolean; menuCollapsed: boolean;
}) {
  const listHidden = useRailFolded() && folds;
  const flyout = useRailFlyout();
  const open = !listHidden || flyout;
  const pick = (next: RailView) => {
    if (open && view === next) { closeRailList(); return; }
    setRailView(next);
    if (listHidden) {
      if (splitFold) setRailFlyout(true);
      else setRailCollapsed('list', false);
    }
  };
  const choice = (name: 'bots' | 'rooms', label: string) => <button type="button" className="rail-strip-button" aria-label={label} title={label}
    aria-pressed={open && view === name} aria-current={!open && mainActive === name ? 'page' : undefined} onClick={() => pick(name)}><StripIcon name={name}/></button>;
  return <nav className="rail-strip" aria-label="Rail views">
    {choice('bots', 'Agents')}{rooms && choice('rooms', 'Rooms')}
    {folds && files && <button id="files-button" type="button" className="rail-strip-button" aria-label="Files" title="Files" data-rail-tooltip="Files"
      aria-pressed={open && view === 'files'} aria-current={open && filesCurrent ? 'page' : undefined} onClick={() => {
        if (open && view === 'files') { closeRailList(); return; }
        onOpenFiles();
      }}><StripIcon name="files"/></button>}
    <span className="rail-strip-spacer"/>
    {/* The icon menu needs hover for its names, so a touch screen keeps the named menu and has no fold control. */}
    {folds && <button type="button" className="rail-strip-button" aria-controls="rail-menu" aria-expanded={!menuCollapsed}
      aria-label="Rail menu" title={railToggleTip('menu', menuCollapsed)} onClick={() => setRailCollapsed('menu', !menuCollapsed)}><NavIcon name={menuCollapsed ? 'menuShow' : 'menuHide'}/></button>}
  </nav>;
}

function RailActiveIndicator({view}: {view: RailView}) {
  const ref = useRef<HTMLDivElement>(null);
  const [box, setBox] = useState<{left: number; top: number; height: number; accent: string; ready: boolean}>({left: 0, top: 0, height: 0, accent: '', ready: false});
  useLayoutEffect(() => {
    const el = ref.current, rail = el?.parentElement;
    if (!rail || !el) return;
    let frame = 0, scrollReset = 0, viewReset1 = 0, viewReset2 = 0;
    const measure = () => {
      if ((view !== 'bots' && view !== 'rooms') || !rail.offsetHeight) {
        setBox(b => (b.height || b.ready ? {...b, height: 0, ready: false} : b));
        return;
      }
      const inRoom = document.body.classList.contains('room-open');
      const activeRoom = rail.querySelector<HTMLElement>('#room-list .bot-item.active');
      const activeAssistant = rail.querySelector<HTMLElement>('.assistant-rail .bot-item.active');
      const row = view === 'rooms'
        ? (inRoom && activeRoom ? (activeRoom.closest<HTMLElement>('.bot-rail-row') ?? activeRoom) : null)
        : (inRoom ? null : ((activeAssistant ? (activeAssistant.closest<HTMLElement>('.bot-rail-row') ?? activeAssistant) : null)
          ?? rail.querySelector<HTMLElement>('#bot-list li.bot-rail-row[data-current="true"]')));
      if (!row || !row.offsetHeight) {
        setBox(b => (b.height || b.ready ? {...b, height: 0, ready: false} : b));
        return;
      }
      const railRect = rail.getBoundingClientRect();
      const rowRect = row.getBoundingClientRect();
      const scrollList = row.closest<HTMLElement>('#bot-list, #room-list');
      let visTop = rowRect.top, visBot = rowRect.bottom;
      if (scrollList) {
        const listRect = scrollList.getBoundingClientRect();
        visTop = Math.max(visTop, listRect.top);
        visBot = Math.min(visBot, listRect.bottom);
      }
      const height = Math.max(0, visBot - visTop);
      const left = rowRect.left - railRect.left;
      const top = visTop - railRect.top;
      const accent = row.dataset.accent || '';
      setBox(prev => (prev.left === left && prev.top === top && prev.height === height && prev.accent === accent
        ? prev
        : {left, top, height, accent, ready: prev.height > 0 || prev.ready}));
    };
    const schedule = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(measure);
    };
    el.style.transition = 'none';
    measure();
    viewReset1 = requestAnimationFrame(() => {
      viewReset2 = requestAnimationFrame(() => { el.style.transition = ''; });
    });
    const mo = new MutationObserver(records => {
      if (records.every(r => r.target === el)) return;
      schedule();
    });
    mo.observe(document.body, {attributes: true, attributeFilter: ['class']});
    mo.observe(rail, {subtree: true, childList: true, attributes: true, attributeFilter: ['data-current', 'class', 'data-accent']});
    const ro = new ResizeObserver(schedule);
    ro.observe(rail);
    const botList = rail.querySelector('#bot-list');
    const roomList = rail.querySelector('#room-list');
    if (botList) ro.observe(botList);
    if (roomList) ro.observe(roomList);
    const onScroll = () => {
      el.style.transition = 'none';
      measure();
      cancelAnimationFrame(scrollReset);
      scrollReset = requestAnimationFrame(() => { el.style.transition = ''; });
    };
    botList?.addEventListener('scroll', onScroll, {passive: true});
    roomList?.addEventListener('scroll', onScroll, {passive: true});
    return () => {
      cancelAnimationFrame(frame);
      cancelAnimationFrame(scrollReset);
      cancelAnimationFrame(viewReset1);
      cancelAnimationFrame(viewReset2);
      el.style.transition = '';
      mo.disconnect();
      ro.disconnect();
      botList?.removeEventListener('scroll', onScroll);
      roomList?.removeEventListener('scroll', onScroll);
    };
  }, [view]);
  return <div ref={ref} className={'bot-rail-indicator' + (box.ready ? ' is-ready' : '')} data-accent={box.accent || undefined} aria-hidden="true"
    style={{height: box.height, transform: `translate3d(${box.left}px, ${box.top}px, 0)`, opacity: box.height > 0 ? 1 : 0}}/>;
}

function PanelTabIndicator({active}: {active: string}) {
  const ref = useRef<HTMLSpanElement>(null);
  const [box, setBox] = useState<{left: number; top: number; width: number; ready: boolean}>({left: 0, top: 0, width: 0, ready: false});
  useLayoutEffect(() => {
    const parent = ref.current?.parentElement;
    if (!parent) return;
    const measure = () => {
      const btn = parent.querySelector<HTMLElement>('button[aria-pressed="true"]');
      if (!btn || !btn.offsetWidth) { setBox(b => (b.width ? {...b, width: 0} : b)); return; }
      setBox(prev => ({
        left: btn.offsetLeft,
        top: btn.offsetTop + btn.offsetHeight - 2,
        width: btn.offsetWidth,
        ready: prev.width > 0 || prev.ready,
      }));
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(parent);
    return () => ro.disconnect();
  }, [active]);
  return <span ref={ref} className={'panel-tab-indicator' + (box.ready ? ' is-ready' : '')} aria-hidden="true"
    style={{width: box.width, transform: `translate3d(${box.left}px, ${box.top}px, 0)`, opacity: box.width > 0 ? 1 : 0}}/>;
}

const PANEL_MIN = 260, PANEL_MAX = 760, PANEL_STEP = 32, PANEL_STORAGE_KEY = 'dezk.panelWidth';
function readSavedPanelWidth(): number | null {
  try {
    const raw = Number(localStorage.getItem(PANEL_STORAGE_KEY));
    return Number.isFinite(raw) && raw >= PANEL_MIN && raw <= PANEL_MAX ? raw : null;
  } catch { return null; }
}
function savePanelWidth(width: number | null) {
  try {
    if (width === null) localStorage.removeItem(PANEL_STORAGE_KEY);
    else localStorage.setItem(PANEL_STORAGE_KEY, String(Math.round(width)));
  } catch { /* storage unavailable */ }
}
function clampPanelWidth(width: number) {
  const max = Math.min(PANEL_MAX, Math.max(PANEL_MIN, window.innerWidth - 420));
  return Math.round(Math.max(PANEL_MIN, Math.min(max, width)));
}
function PanelSplitter({width, onResize}: {width: number | null; onResize: (next: number | null) => void}) {
  const currentWidth = () => {
    const el = document.getElementById('panel');
    return el ? el.getBoundingClientRect().width : (width ?? 300);
  };
  return <div className="panel-splitter-anchor">
    <div className="pane-splitter panel-splitter" role="separator" aria-orientation="vertical" tabIndex={0}
      aria-label="Resize side panel" aria-valuemin={PANEL_MIN} aria-valuemax={PANEL_MAX}
      aria-valuenow={Math.round(width ?? 300)}
      title="Drag to resize panel (double-click to reset)"
      onDoubleClick={() => { onResize(null); savePanelWidth(null); }}
      onPointerDown={event => {
        if (event.button !== 0) return;
        event.preventDefault();
        const startX = event.clientX, startW = currentWidth(), target = event.currentTarget;
        let latest = startW;
        target.setPointerCapture(event.pointerId);
        document.body.classList.add('resizing-panel');
        const drag = (moved: PointerEvent) => {
          latest = clampPanelWidth(startW + (startX - moved.clientX));
          onResize(latest);
        };
        const stop = () => {
          document.body.classList.remove('resizing-panel');
          savePanelWidth(latest);
          target.removeEventListener('pointermove', drag);
          target.removeEventListener('pointerup', stop);
          target.removeEventListener('pointercancel', stop);
        };
        target.addEventListener('pointermove', drag);
        target.addEventListener('pointerup', stop);
        target.addEventListener('pointercancel', stop);
      }}
      onKeyDown={event => {
        if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
          event.preventDefault();
          const next = clampPanelWidth(currentWidth() + (event.key === 'ArrowLeft' ? PANEL_STEP : -PANEL_STEP));
          onResize(next);
          savePanelWidth(next);
        } else if (event.key === 'Home') {
          event.preventDefault();
          onResize(null);
          savePanelWidth(null);
        }
      }}/>
  </div>;
}

function App({data, options}: {data: Bootstrap; options: Options}) {
  const simple = useSimpleMode();
  const {shell, member, snapshots, notices} = data;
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
  const csrf = options.csrf;
  const initial = parseRoute(location.hash);
  // ADR 0178: the panes beside the chat, carried in the route.
  const panes = usePanes();
  // ADR 0188 amendment (2026-10-21): whether Files asks before Move to Trash.
  useState(() => initFilesPreferences(member?.appearance?.confirm_trash, member?.appearance?.files_preferences_url, csrf));
  // The member's own order of their bot list.
  useState(() => initBotOrder(member?.appearance?.bot_order, member?.appearance?.bot_order_url, csrf));
  // An old link to a drawer that is now an extension's Account page opens that page.
  const oldPage = pageOfOldDrawer(initial.drawer);
  const opening: Drawer | null = (oldPage ? 'account' : initial.drawer)
    || (notices.connector ? 'connectors' : null)
    || (shell.settings && (notices.settings || notices.network || notices.connector_result) ? 'settings' : null);
  const [drawer, setDrawer] = useState<Drawer | null>(opening);
  // An extension's page may be a tab of Connections; the Account row stays.
  const [connectorsTab, setConnectorsTab] = useState<string>('connections');
  const tabPage = extensionPages().find(page => page.tab && member && page.shown(data.shell));
  const commandPages = extensionPages().filter(page => page.command);
  const drawers = drawersOf(shell), rails = railsOf(shell);
  // docs/editions.md (amendment of 2026-11-26): an extension's approval list and its notices come from its slot entries.
  const approvalRoutes = useSlot('approval.card').map(entry => (entry.data as ApprovalListData | undefined)?.routes?.(shell)).find(Boolean);
  const settingsNotices = useSlot('settings.tab').map(entry => [entry.id, (entry.data as SettingsTabData | undefined)?.notice?.(data)] as const)
    .filter((item): item is readonly [string, string] => Boolean(item[1]));
  const extensionDrawer = (name: Drawer | null) => drawers.some(item => item.id === name);
  // The open Account page, carried in the route's section.
  const [accountPage, setAccountPage] = useState<AccountPage | null>(oldPage ? oldPage.id : initial.drawer === 'account' ? accountPageOf(initial.section) : null);
  // docs/editions.md: the Admin tabs that this edition has a panel for: the open tabs and the offered tabs of an extension.
  // The shell may list a tab that the edition does not have; the page then shows no tab for it.
  const extensionTabs = useSlot('settings.tab').map(entry => entry.id);
  // A member who neither edits the network policy nor decides its access requests sees the Network tab only for an
  // offered section of an extension or a notice: the tab would otherwise be empty.
  const networkSections = useSlot('connections.section').filter(entry => (entry.data as {place?: string} | undefined)?.place === 'network-tab');
  const network = snapshots.network as {can_edit_policy?: boolean; egress_action?: string} | null | undefined;
  const networkEmpty = network?.can_edit_policy === false && !network.egress_action && !networkSections.length && !notices.network;
  const companyTabs = shell.company_tabs.filter(name => ((TABS as readonly string[]).includes(name) || extensionTabs.includes(name))
    && !(name === 'network' && networkEmpty));
  const companyTab = companyTabs.includes(shell.company_tab) ? shell.company_tab : companyTabs[0] ?? shell.company_tab;
  const railTabs = railTabsOf(companyTabs);
  const [tab, setTab] = useState<Tab>(initial.tab && companyTabs.includes(initial.tab) ? initial.tab : companyTab);
  const [panel, setPanel] = useState<'' | 'panel-hidden' | 'panel-shown'>('');
  const [panelWidth, setPanelWidth] = useState<number | null>(() => readSavedPanelWidth());
  const [simplePanel, setSimplePanel] = useState<'computer' | 'routines' | 'skills' | 'edit' | null>(null);
  const [panelView, setPanelView] = useState<'computer' | 'skills' | 'routines' | 'edit'>('computer');
  // The owner (2026-11-02): Simple mode edits an agent from its row menu, in the same panel.
  // The owner (2026-11-02): one tabbed agent panel in both modes: Computer, Routines, Skills and Edit agent.
  const shownPanelView = simple ? simplePanel || 'computer' : panelView;
  const showPanelView = (view: 'computer' | 'skills' | 'routines' | 'edit') => simple ? setSimplePanel(view) : setPanelView(view);
  const simpleNow = useRef(simple); simpleNow.current = simple;
  const [expanded, setExpanded] = useState(false);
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
  const [alertUnread, setAlertUnread] = useState(0);
  const [serviceUnavailable, setServiceUnavailable] = useState(false);
  const opener = useRef<Element | null>(null);
  const settingsTabs = useRef<HTMLDivElement>(null);
  // The setup list and its badges read once at start and again when the Overview opens.
  useEffect(() => {
    if (shell.company_tabs.includes('overview') && (drawer === null || drawer === 'settings' && tab === 'overview')) void loadSetup();
  }, [drawer, tab]);
  const started = useRef(false);
  const desktop = shell.desktop;
  const canOpenDesktop = desktop.provisioned && desktop.configured && !desktop.locked_down;
  const filesAvailable = Boolean(member && shell.chat && desktop.configured && !desktop.locked_down);
  const phone = usePhone();
  // A link with a Files pane opens the rail on the Files tree, on a wide screen.
  useState(() => { if (filesAvailable && initial.panes.includes('files') && !initial.popout && !phone) setRailView('files'); });
  const chosenView = useRailView();
  useEffect(() => subscribeServiceHealth(setServiceUnavailable), []);
  const available = (name: Drawer) => name === 'connectors' || name === 'account' || (name === 'apps' && Boolean(member))
    || (name === 'alerts' && Boolean(shell.alerts && member))
    || (shell.chat && name === 'chat-bots')
    || extensionDrawer(name) || (name === 'settings' && shell.settings) || (name === 'activity' && Boolean(shell.activity));

  // Manage computer (status, network, maintenance) is a closed section under the panel's screen.
  const [manageOpen, setManageOpen] = useState(false);
  function open(name: Drawer) {
    if (!available(name)) return;
    opener.current = document.activeElement;
    if (name === 'account') setAccountPage(null);
    setDrawer(name);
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
  useEffect(() => { if (initial.drawer === 'account') followMoved(initial.section); }, []);
  /* The breadcrumb's list: the rail shows it and its current item takes focus. */
  function crumbList(view: RailView) {
    setDrawer(null);
    setRailView(view);
    requestAnimationFrame(() => document.querySelector<HTMLElement>(view === 'rooms'
      ? '#navigation-rail [data-room][aria-current="page"], #navigation-rail [data-room]'
      : '#navigation-rail .bot-item.active, #navigation-rail .bot-item')?.focus());
  }
  function close(restoreFocus = false) {
    setDrawer(null);
    if (restoreFocus) {
      const target = opener.current instanceof HTMLElement && opener.current.getClientRects().length
        ? opener.current : document.getElementById('open-navigation');
      (target as HTMLElement | null)?.focus();
    }
  }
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
  // ADR 0178: the activity view polls only while its page is open.
  useEffect(() => {
    const root = drawer === 'activity' ? document.getElementById('activity-view') : null;
    if (!root) return;
    const view = mountActivityView(root, readActivity, (onData, signal) => {
      const stream = (window as any).platformActivityStream;
      if (!stream) return Promise.reject(new Error('Chat access is unavailable.'));
      return stream(onData, signal);
    });
    return () => view.clear();
  }, [drawer]);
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
  useLayoutEffect(() => {
    if (drawer !== 'settings') return;
    const strip = settingsTabs.current, active = strip?.querySelector<HTMLElement>('.tab.active');
    if (!strip || !active) return;
    const stripBox = strip.getBoundingClientRect(), activeBox = active.getBoundingClientRect();
    if (activeBox.left < stripBox.left) strip.scrollLeft -= stripBox.left - activeBox.left;
    else if (activeBox.right > stripBox.right) strip.scrollLeft += activeBox.right - stripBox.right;
  }, [drawer, tab]);

  // The controllers and islands start once, into the elements rendered above.
  useLayoutEffect(() => {
    if (started.current) return;
    started.current = true;
    const byId = (id: string) => document.getElementById(id);
    const views: {clear?: () => void}[] = [];
    const recovery = byId('session-recovery-view');
    if (recovery) (window as any).platformSessionRecovery = mountSessionRecovery(recovery, options.loginUrl);
    // Warn before an idle sign-out and before the maximum session length.
    const warning = byId('session-warning-view');
    if (warning) views.push(mountSessionWarning(warning));
    // The status line shows only when the chat is not healthy (the owner, 2026-10-22).
    const statusLine = byId('chat-status');
    if (statusLine) watchChatStatus(statusLine);
    // The sign-in page offers this way of signing in next time, on this device only.
    const {sign_in_method: method, email} = data.account;
    rememberSignIn(method, email);
    // Start the member's computer after a fresh sign-in. The chip shows its progress or refusal;
    // the start opens no desktop, and the edge checks the start as it does a click on the chip.
    if (data.start_computer) void startComputerAfterSignIn();
    if (shell.chat) {
      const status = byId('chat-status')!, error = byId('chat-error')!, botLine = byId('chat-bot-line')!;
      const chat = startChat({
        history: byId('chat-history')!, composer: byId('chat-composer')!, schedules: byId('chat-schedule-root'),
        skills: byId('chat-skills-root'),
        openSkills: () => window.dispatchEvent(new CustomEvent('platform:bot-skills')), openComputers: member ? () => window.dispatchEvent(new CustomEvent('platform:manage-computer')) : undefined, botsSection: byId('chat-bots'), csrf, assistantBots: Boolean(shell.assistant_bots),
        computerSetup: member?.computer_setup,
        templateSkills: member?.appearance?.template_skills_url ? {done: member.appearance.template_skills_done ?? [], url: member.appearance.template_skills_url} : undefined,
        gettingStarted: member?.appearance?.getting_started_url ? {due: member.appearance.getting_started_due === true, url: member.appearance.getting_started_url} : undefined,
        openModelKeys: shell.settings && shell.company_tabs.includes('models')
          ? () => { window.dispatchEvent(new Event('platform:model-keys')); setTab('models'); open('settings'); } : undefined,
        status: text => { status.textContent = text; },
        failure: message => { error.textContent = message; error.hidden = false; },
        clearFailure: () => { error.hidden = true; },
        botLine: name => { if (name === null) botLine.hidden = true; else { botLine.textContent = name; botLine.hidden = false; } },
        caption: text => { const caption = byId('screen-caption'); if (caption) caption.textContent = text; },
        // The owner (2026-10-19): no Saved link beside Copy link; the address carries the conversation.
        conversationLink: id => { (byId('conversation-link') as HTMLAnchorElement).href = '/#conversation=' + id; },
      });
      byId('chat-starters')?.addEventListener('click', event => {
        const button = (event.target as Element).closest('button[data-prompt]') as HTMLElement | null;
        if (button) chat.draft(button.dataset.prompt!);
      });
    }
    startDesktop({
      frame: byId('desktop-frame') as HTMLIFrameElement, placeholder: byId('desktop-placeholder')!,
      controlsRoot: byId('desktop-controls-view'),
      legacy: {status: byId('desktop-status'), note: byId('desktop-note')},
      clipboard: {controls: byId('desktop-clipboard'), copy: byId('copy-from-desktop') as HTMLButtonElement,
        paste: byId('paste-to-desktop') as HTMLButtonElement, terminal: byId('paste-to-terminal') as HTMLButtonElement,
        status: byId('desktop-clipboard-status')},
      csrf, available: canOpenDesktop,
      initialStatus: !desktop.provisioned ? 'Not set up yet' : canOpenDesktop ? 'Computer off' : 'Unavailable',
      initialCaption: 'Cloud computer', initialNote: desktopNote(shell),
      expandScreen: on => setExpanded(on),
    });
    if (snapshots.connections && byId('connections-view')) {
      const view = mountConnections(byId('connections-view')!, snapshots.connections, csrf);
      // Closing the drawer discards partially entered credentials, never stores them.
      const connectors = byId('connectors')!;
      const observer = new MutationObserver(() => { if (connectors.hidden) view.reset(); else void view.refresh(); });
      if (!connectors.hidden) void view.refresh();
      observer.observe(connectors, {attributes: true, attributeFilter: ['hidden']});
      window.addEventListener('pagehide', () => view.reset());
      views.push({clear: () => { observer.disconnect(); view.clear(); }});
    }
    // docs/editions.md (amendment of 2026-11-26): an extension's Company page (slot shell.drawer) mounts its own view.
    for (const item of drawers) if (byId(`${item.id}-view`)) views.push(item.mount(byId(`${item.id}-view`)!, shell));
    if (snapshots.company && byId('company-overview-view'))
      views.push(mountCompany(byId('company-overview-view')!, byId('company-people-view'), snapshots.company, csrf));
    if (snapshots.models && byId('model-setup-view')) {
      const unavailable = shell.model_selection_available === false, chosen = !!snapshots.models.selected;
      views.push(mountModelsPage(byId('model-setup-view')!, {models: snapshots.models, setup: snapshots.model_setup,
        savedStatus: {text: shell.models_current_label || 'No model selected', tone: unavailable || !chosen ? 'warn' : 'ok'},
        saved: <section className="model-current" aria-label="Saved company default">
          <p className="muted">Choose the fallback model for {organization}. Groups can set another default. Members with a choice can select another allowed model for each agent.</p>
          <p className="model-review" id="model-review-current"><strong>Review model:</strong> {shell.models_review_label
            ? `${shell.models_review_label}. It checks agent commands and connector actions; a security administrator changes it in People › Groups.`
            : 'None selected. A security administrator chooses one in People › Groups.'}</p>
          {unavailable && <p id="model-selection-unavailable" className="model-choice-warning" role="status">The saved company default is unavailable. Choose an available model for agents that follow this default.</p>}
          {shell.model_selection_detail && <ModelSelectionDetails detail={shell.model_selection_detail}/>}</section>}, csrf));
    }
    const islands: [string, string, (root: HTMLElement, data: any, csrf: string) => {clear?: () => void}][] = [
      ['connector_catalog', 'connector-catalog-view', mountConnectorCatalog as any],
      ['company_plugins', 'company-plugins-view', mountCompanyPlugins as any],
      ['network', 'network-view', mountNetwork as any],
      ['groups', 'company-groups-view', mountGroups as any],
      ['security', 'company-security-view', mountSecurity as any],
      ['activity', 'activity-settings-view', mountActivitySettings as any],
      ['voice', 'voice-settings-view', mountVoiceSettings as any],
    ];
    for (const [name, id, mountIsland] of islands)
      if (snapshots[name] && byId(id)) views.push(mountIsland(byId(id)!, snapshots[name], csrf));
    if (shell.admin_assistant && byId('assistant-rail') && byId('assistant-main'))
      views.push(mountAssistantShell({rail: byId('assistant-rail')!, main: byId('assistant-main')!, shell}));
    // ADR 0209 phase 2: the page relays the assistant bots' answered calls and shows their cards.
    if (shell.assistant_bots) views.push(mountAssistantBots(byId('assistant-bot-side')));
    for (const item of rails) if (byId(`${item.id}-rail`) && byId(`${item.id}-main`))
      views.push(item.mount({rail: byId(`${item.id}-rail`)!, main: byId(`${item.id}-main`)!}));
    if (snapshots.rooms && byId('room-rail') && byId('room-main') && byId('room-panel'))
      views.push(mountRoomShell({rail: byId('room-rail')!, main: byId('room-main')!, panel: byId('room-panel')!}, snapshots.rooms, csrf));
    let cleared = false;
    window.addEventListener('platform-signed-out', () => {
      if (cleared) return;
      cleared = true;
      for (const view of views) view.clear?.();
      for (const input of document.querySelectorAll<HTMLInputElement>('#settings input[type=password]')) input.value = '';
    });
    wireMobileNavigation();
  }, []);

  const organization = member?.organization;
  const menuCollapsed = useRailSection('menu');
  // The Company group shows only the entries this member's capabilities open (ADR 0178).
  const company = Boolean(member) || drawers.length > 0 || shell.settings || Boolean(shell.activity);
  // Console v2: Company › People is its own page with the People and Groups tabs;
  // Admin keeps the other tabs. Both are views of one drawer, so tab= links keep working.
  const peopleTabs = companyTabs.filter(name => PEOPLE_TABS.includes(name));
  const peoplePage = peopleTabs.includes(tab);
  const shownTabs = peoplePage ? peopleTabs : companyTabs.filter(name => !PEOPLE_TABS.includes(name));
  const name = member?.display_name || data.account.email;
  const menuFolds = useMenuFolds(phone);
  const railView: RailView = chosenView === 'files' && !filesAvailable || chosenView === 'rooms' && !shell.rooms ? 'bots' : chosenView;
  const filesRail = railView === 'files' && !phone && !panes.popout;
  // The owner (2026-11-07): beside split panes the icon strip stays and the list opens over the panes.
  const splitFold = Boolean(panes.shown.length && shell.chat && !panes.popout && !filesRail);
  useLayoutEffect(() => setRailSplit(splitFold), [splitFold]);
  const openFiles = () => {
    if (phone || panes.popout) { openBeside({kind: 'files'}); return; }
    setRailView('files');
    if (menuFolds && railFolded()) {
      if (splitFold) setRailFlyout(true);
      else setRailCollapsed('list', false);
    }
    // The Files view keeps the rail beside split panes, so the rail leaves its sheet.
    if (document.getElementById('navigation-rail')?.parentElement?.id === 'mobile-navigation') document.getElementById('close-navigation')?.click();
  };
  // The owner (2026-11-03): without a display name the account shows the email's name part; the email is in its menu.
  const emailName = data.account.email.split('@')[0] || data.account.email;
  const shownName = member?.display_name && member.display_name.trim().toLowerCase() !== data.account.email.trim().toLowerCase()
    ? member.display_name : emailName;
  // The owner (2026-10-23, 2026-11-04): while a built-in assistant is open, the panel's views are About, Routines and Skills.
  const assistantsOn = Boolean(shell.admin_assistant || rails.length);
  const [openAssistants, setOpenAssistants] = useState<string[]>([]);
  const [assistantView, setAssistantView] = useState<PanelView>('about');
  const assistantOpen = openAssistants.length > 0;
  // The owner (2026-11-25): an assistant bot's Routines view holds that assistant's routines (assistant-bots.tsx).
  const listedBots = useListedBots();
  const assistantBot = Boolean(shell.assistant_bots && listedBots.bots.find(bot => bot.id === listedBots.current)?.kind);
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
  // ADR 0202: the commands whose controls this page owns. Each does what its control does.
  useEffect(() => {
    if (!shell.chat) return;
    const inRoom = () => document.body.classList.contains('room-open');
    const fullOnly = (what: string) => new CommandRefused(`${what} are in the full layout. Choose Full in Account, Appearance.`);
    setCommandHandler('files', () => {
      if (!filesAvailable) throw new CommandRefused('Files are not available for your account.');
      openFiles();
      return 'Files are open.';
    });
    setCommandHandler('computer', () => {
      if (simple) setSimplePanel('computer'); else setPanel('panel-shown');
      return 'The computer is shown.';
    });
    setCommandHandler('settings', () => {
      if (simple) throw fullOnly('Agent settings');
      if (inRoom()) throw new CommandRefused('Close the room to edit an agent.');
      document.getElementById('open-settings')?.click();
      return 'Agent settings are open.';
    });
    setCommandHandler('model', () => {
      if (simple) throw fullOnly('Model choices');
      const detail = {opened: false, missing: false};
      window.dispatchEvent(new CustomEvent(OPEN_MODEL_PICKER, {detail}));
      if (!detail.opened && detail.missing) throw new CommandRefused(NO_WORKING_MODEL);
      if (!detail.opened) throw new CommandRefused('There is no other model to choose for this agent.');
      return 'The model choice is open.';
    });
    // The chat commands of an extension's Account pages: each opens its page.
    for (const page of commandPages) setCommandHandler(page.command!.name, () => {
      if (!member) throw new CommandRefused(page.command!.refused);
      opener.current = document.activeElement; setAccountPage(page.id); setDrawer('account');
      return `${page.name} is open.`;
    });
    // ADR 0204: the same search as the box of the conversation list, with the rest of the text.
    setCommandHandler('search', async text => {
      const checked = checkQuery(text);
      if ('problem' in checked) throw new CommandRefused(checked.problem);
      setRailView('bots');
      window.dispatchEvent(new CustomEvent('platform:conversation-search', {detail: {query: text.trim()}}));
      // A folded list opens over the content; on a phone or a touch screen beside split panes the list is a sheet.
      if (menuFolds && railFolded()) setRailFlyout(true); else document.getElementById('open-navigation')?.click();
      try { return await searchConversations(text, {announce: false}); }
      catch (error) { throw new CommandRefused(error instanceof SearchRefused ? error.message : 'The search did not work. Try again in a moment.'); }
    });
    setCommandHandler('room', () => {
      if (!shell.rooms) throw new CommandRefused('Rooms are not available for your company.');
      crumbList('rooms');
      if (phone) document.getElementById('open-navigation')?.click();
      return 'Your rooms are shown.';
    });
    return () => { for (const command of ['files', 'computer', 'settings', 'model', 'search', 'room', ...commandPages.map(page => page.command!.name)]) setCommandHandler(command, null); };
  });
  // Owner request 2026-10-23: the top bar computer chip opens the Computer panel, as /computer does.
  const openComputer = () => {
    if (simple) setSimplePanel('computer'); else setPanel('panel-shown');
    requestAnimationFrame(() => document.getElementById('computer')?.scrollIntoView({block: 'nearest'}));
  };
  // A restart hint or an older link opens the Computer tab with Manage computer open.
  useEffect(() => {
    const manage = () => {
      showPanelView('computer'); openComputer(); setManageOpen(true);
      requestAnimationFrame(() => document.getElementById('manage-computer')?.scrollIntoView({block: 'nearest'}));
    };
    window.addEventListener('platform:manage-computer', manage);
    return () => window.removeEventListener('platform:manage-computer', manage);
  });
  // The company pages have no bot in view, so the chip hides there; rooms and assistants hide it in the chip.
  const companyPage = drawer === 'settings' || extensionDrawer(drawer) || drawer === 'activity';
  const hidePanel = <button id="collapse-panel" className="panel-hide" type="button" title="Hide panel" aria-label="Hide panel" onClick={() => simple ? setSimplePanel(null) : setPanel('panel-hidden')}>Hide <span aria-hidden="true"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" focusable="false"><path d="M18 6L6 18M6 6l12 12"/></svg></span></button>;
  const computerChip = <ComputerChip csrf={csrf} hidden={companyPage} onOpen={openComputer}/>;
  // The chat header is the run's control where it shows (a phone, a room, an assistant, the split
  // layout); elsewhere the agent float carries the run state and Stop, so nothing moves when a run starts.
  // Owner, 2026-11-14: with a mouse the strip stays beside split panes, so split panes keep
  // the float and drop the top bar too; a touch screen, whose rail is a sheet, and a popped-out pane keep both.
  const roomOpen = useBodyClass('room-open');
  const fineHover = useMediaQuery(FINE_HOVER_QUERY);
  const splitTopBar = !!(panes.shown.length && shell.chat) && (!!panes.popout || !fineHover);
  const headerControls = phone || roomOpen || assistantOpen || splitTopBar;
  const statusPills = <StatusPills onOpen={kind => { if (kind === 'app') open('apps'); else { open('account'); setAccountPage(reachPage(kind)); } }}/>;
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [advancedPos, setAdvancedPos] = useState<{left: number; bottom: number}>({left: 54, bottom: 52});
  const advancedBtnRef = useRef<HTMLButtonElement>(null);
  const advancedMenuRef = useRef<HTMLDivElement>(null);
  useEffect(() => { if (!simple) setAdvancedOpen(false); }, [simple]);
  useLayoutEffect(() => {
    if (!advancedOpen || !advancedBtnRef.current) return;
    const rect = advancedBtnRef.current.getBoundingClientRect();
    setAdvancedPos({
      left: Math.min(rect.right + 6, window.innerWidth - 200),
      bottom: Math.max(8, window.innerHeight - rect.bottom),
    });
  }, [advancedOpen]);
  useEffect(() => {
    if (!advancedOpen) return;
    const onPointer = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (target && (advancedBtnRef.current?.contains(target) || advancedMenuRef.current?.contains(target))) return;
      setAdvancedOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        setAdvancedOpen(false);
        advancedBtnRef.current?.focus();
      }
    };
    document.addEventListener('pointerdown', onPointer);
    document.addEventListener('keydown', onKey, true);
    return () => {
      document.removeEventListener('pointerdown', onPointer);
      document.removeEventListener('keydown', onKey, true);
    };
  }, [advancedOpen]);
  const advancedItems: {id: string; label: string; glyph: NavIconName | NavIconDrawn; current: boolean; onOpen: () => void}[] = simple && shell.settings ? [
    ...(member ? [{id: 'apps', label: 'Shared', glyph: 'shared' as NavIconName, current: drawer === 'apps', onOpen: () => open('apps')}] : []),
    ...(shell.activity ? [{id: 'activity', label: 'Activity', glyph: 'activity' as NavIconName, current: drawer === 'activity', onOpen: () => open('activity')}] : []),
    ...(peopleTabs.length > 0 ? [{id: 'people', label: 'People', glyph: 'people' as NavIconName, current: drawer === 'settings' && peoplePage, onOpen: () => { if (!peoplePage) setTab(peopleTabs[0]); open('settings'); }}] : []),
    ...railTabs.map(item => ({id: item.id, label: item.title, glyph: item.glyph, current: drawer === 'settings' && tab === item.id, onOpen: () => { setTab(item.id); open('settings'); }})),
    ...drawers.map(item => ({id: item.id, label: item.title, glyph: item.glyph, current: drawer === item.id, onOpen: () => { open(item.id); item.onOpen?.(); }})),
  ] : [];
  return <>
    {serviceUnavailable && <div id="service-disconnected" className="service-disconnected" role="alert">
      <strong>Server connection lost.</strong>
      <span>Chat, approvals, and computer controls are unavailable. Trying to reconnect…</span>
      <button type="button" className="secondary" onClick={requestServiceProbe}>Retry now</button>
    </div>}
    {member && data.announcements && <Announcements key={data.announcements.context} config={data.announcements} csrf={options.csrf}/>}
    <UpdateNotices/>
    <TopBar onAbout={member ? () => { opener.current = document.activeElement; setAccountPage('help'); setDrawer('account'); } : undefined} organization={organization} logoUrl={member?.logo_url} lost={serviceUnavailable} rooms={Boolean(shell.rooms)}
      computer={filesAvailable && phone ? computerChip : undefined}
      companyPages={shell.settings ? companyTabs.map(name => ({
        // The owner (2026-10-24): Go to says "Security settings" for the Security tab.
        label: name === 'people' || railTabs.some(item => item.id === name) ? shell.company_tab_labels[name]
          : `${PEOPLE_TABS.includes(name) ? 'People' : 'Admin'} › ${name === 'security' ? 'Security settings' : shell.company_tab_labels[name]}`,
        open: () => { setTab(name); open('settings'); }})).concat(companyTabs.includes('security') ? useSlot('security.overview').flatMap(entry => {
        // An extension's Security section opens through the route, which the drawer and the Security tab both follow.
        const {goTo, section} = entry.data as SecurityOverview;
        return goTo && section ? [{label: `Admin › ${goTo}`, open: () => {
          location.hash = formatRoute({...parseRoute(location.hash), drawer: 'settings', tab: 'security', section}); }}] : [];
      }) : []) : []}
      account={<AccountMenu name={shownName} email={data.account.email} logoutUrl={data.account.logout_url} privacyUrl={data.account.privacy_url} csrf={csrf}
        pages={extensionPages().filter(page => page.menu).map(page => ({id: page.id, name: page.name}))}
        onOpen={page => { if (!page) { open('account'); return; } opener.current = document.getElementById('account-button'); setAccountPage(page); setDrawer('account'); }}/>}/>
    <div className={'app' + (simple ? simplePanel ? ' panel-shown' : ' panel-hidden' : panel ? ' ' + panel : '') + (drawer ? ' drawer-open' : '') + (panes.shown.length && shell.chat ? ' split' : '') + (panes.shown.some(pane => pane.kind === 'skill') ? ' skill-beside' : '') + (splitTopBar ? ' split-top-bar' : '') + (panes.popout && shell.chat ? ' popout' : '') + (filesRail ? ' files-view' : '')} id="app"
      style={(panes.shown.length && shell.chat) || panelWidth ? {
        ...(panes.shown.length && shell.chat ? {['--pane-columns' as string]: panes.paneColumns} : {}),
        ...(panelWidth ? {['--panel-w' as string]: `${panelWidth}px`} : {}),
      } : undefined}>
      <aside className="rail" id="navigation-rail" aria-label="Agents" data-view={railView}>
        <RailStrip view={railView} rooms={Boolean(shell.rooms)} files={filesAvailable} filesCurrent={filesRail}
          mainActive={drawer ? null : roomOpen ? 'rooms' : (shell.chat || assistantOpen) ? 'bots' : null}
          onOpenFiles={openFiles} splitFold={splitFold} folds={menuFolds} menuCollapsed={menuCollapsed}/>
        {/* Console v2: the bots come first under Bots; My Work and Company follow.
          * The My Work label moved to the menu heading, so the bots keep their own Bots heading. */}
        <div className="rail-top"><button id="close-navigation" className="icon mobile-navigation-control" type="button" aria-label="Close navigation">×</button></div>
        <div className="rail-bots-head"><h2 className="rail-bots-name">Agents</h2>
          <span id="bot-search-action" className="simple-only"/>
          <button id="new-bot" className="icon" type="button" title="Add an agent" aria-label="Add an agent" onClick={() => open('chat-bots')}>+</button></div>
        {shell.rooms && <div className="rail-rooms-head"><h2 className="rail-bots-name">Rooms</h2>
          <button type="button" className="icon" title="New room" aria-label="New room" onClick={() => document.getElementById('new-room')?.click()}>+</button></div>}
        <label className="search"><NavIcon name="search"/><input id="bot-search" type="search" placeholder={railView === 'rooms' ? 'Find a room' : 'Find an agent'} aria-label="Search agents" autoComplete="off"/></label>
        {/* ADR 0204: the results of a search of the member's own conversations. */}
        {shell.chat && <div id="conversation-search" className="conversation-search-host"></div>}
        {shell.admin_assistant && <div id="assistant-rail" className="assistant-rail" onClick={event => { if ((event.target as Element).closest('button')) close(); }}></div>}
        {rails.map(item => <div key={item.id} id={`${item.id}-rail`} className="assistant-rail" onClick={event => { if ((event.target as Element).closest('button')) close(); }}></div>)}
        <ul id="bot-list" className="bot-list" aria-label="Your agents" onClick={event => { if ((event.target as Element).closest('.bot-item')) close(); }}></ul>
        <RailActiveIndicator view={railView}/>
        {shell.rooms && <div id="room-rail" className="room-rail"></div>}
        {member && <SharedApps/>}
        {filesRail && <RailFiles csrf={csrf}/>}
        {/* Data-icon-menu is the folded menu, only where a pointer can hover for the names; data-phone keeps
          * the strip's icon column, which the stylesheet places, to the wide rail. */}
        <div id="rail-menu" className="rail-bottom" data-phone={phone ? '' : undefined} data-icon-menu={menuFolds && menuCollapsed ? '' : undefined}>
          {/* My Work names the first group; the toggle beside it folds the whole menu, so it keeps the name Menu. */}
          <div className="rail-menu-head"><span className="eyebrow rail-group-name" id="rail-work-name">My Work</span>
            {menuFolds && <button className="rail-section-toggle rail-menu-toggle" type="button" data-rail-toggle="menu" aria-controls="rail-menu"
              aria-expanded={!menuCollapsed} aria-label="Menu" data-rail-tooltip={railToggleTip('menu', menuCollapsed)}>
              <span className="rail-section-chevron" aria-hidden="true">▾</span></button>}</div>
          <div className="rail-group" data-rail-group="work" role="group" aria-labelledby="rail-work-name">
          {shell.alerts && member && <button id="alerts-button" className="rail-link" type="button"
            aria-current={drawer === 'alerts' ? 'page' : undefined}
            aria-label={`Alerts${alertUnread ? ` · ${alertUnread} unread` : ''}`}
            data-rail-tooltip={`Alerts${alertUnread ? ` · ${alertUnread} unread` : ''}`}
            onClick={() => toggleDrawer('alerts')}><NavGlyph name="alerts"/><span className="rail-label">Alerts</span>
            {alertUnread > 0 && <span className="alert-nav-count" aria-hidden="true">{alertUnread > 99 ? '99+' : alertUnread}</span>}</button>}
          {filesAvailable && !menuFolds && <button id="files-button" className="rail-link" type="button" aria-label="Files" data-rail-tooltip="Files"
            aria-current={filesRail ? 'page' : undefined} onClick={openFiles}><NavGlyph name="files"/><span className="rail-label">Files</span></button>}
          <button id="plugins-button" className="rail-link" type="button" aria-current={drawer === 'connectors' ? 'page' : undefined} aria-label="Connections" data-rail-tooltip="Connections" onClick={() => toggleDrawer('connectors')}><NavGlyph name="connections"/><span className="rail-label">Connections</span></button>
          </div>
          {company && <div className="rail-group" data-rail-group="company" role="group" aria-labelledby="rail-company-name">
          <span className="eyebrow rail-group-name" id="rail-company-name">COMPANY</span>
          {member && <button id="apps-button" className="rail-link" type="button" aria-current={drawer === 'apps' ? 'page' : undefined} aria-label="Shared" data-rail-tooltip="Shared" onClick={() => toggleDrawer('apps')}><NavGlyph name="shared"/><span className="rail-label">Shared</span></button>}
          {shell.activity && <button id="activity-button" className="rail-link" type="button" aria-current={drawer === 'activity' ? 'page' : undefined} aria-label="Activity" data-rail-tooltip="Activity" onClick={() => toggleDrawer('activity')}><NavGlyph name="activity"/><span className="rail-label">Activity</span></button>}
          {shell.settings && peopleTabs.length > 0 && <button id="people-button" className="rail-link" type="button" aria-current={drawer === 'settings' && peoplePage ? 'page' : undefined} aria-label="People" data-rail-tooltip="People" onClick={() => { if (drawer === 'settings' && peoplePage) { close(true); return; } if (!peoplePage) setTab(peopleTabs[0]); open('settings'); }}><NavGlyph name="people"/><span className="rail-label">People</span></button>}
          {shell.settings && railTabs.map(item => <button key={item.id} id={`${item.id}-button`} className="rail-link" type="button" aria-current={drawer === 'settings' && tab === item.id ? 'page' : undefined} aria-label={item.title} data-rail-tooltip={item.title} onClick={() => { if (drawer === 'settings' && tab === item.id) { close(true); return; } setTab(item.id); open('settings'); }}><NavGlyph name={item.glyph}/><span className="rail-label">{item.title}</span></button>)}
          {drawers.map(item => <button key={item.id} id={`${item.id}-button`} className="rail-link" type="button" aria-current={drawer === item.id ? 'page' : undefined} aria-label={item.title} data-rail-tooltip={item.title} onClick={() => { if (drawer === item.id) { close(true); return; } open(item.id); item.onOpen?.(); }}><NavGlyph name={item.glyph}/><span className="rail-label">{item.title}</span></button>)}
          {shell.settings && <button id="settings-button" className="rail-link" type="button" aria-current={drawer === 'settings' && !peoplePage && !railTabs.some(item => item.id === tab) ? 'page' : undefined} aria-label="Admin" data-rail-tooltip="Admin" onClick={() => { if (drawer === 'settings' && !peoplePage && !railTabs.some(item => item.id === tab)) { close(true); return; } if (peoplePage) setTab(shownAdminTab(companyTabs, companyTab) as Tab); open('settings'); }}><NavGlyph name="admin"/><span className="rail-label">Admin</span>{companyTabs.includes('overview') && <SetupBadge/>}</button>}
          {advancedItems.length > 0 && <button ref={advancedBtnRef} id="advanced-button" className="rail-link" type="button"
            aria-label="Advanced" data-rail-tooltip="Advanced" aria-haspopup="menu" aria-expanded={advancedOpen}
            aria-current={advancedItems.some(item => item.current) ? 'page' : undefined}
            onClick={() => setAdvancedOpen(v => !v)}>
            <span className="glyph" aria-hidden="true">
              <svg className="nav-icon" width="20" height="20" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true" focusable="false">
                <circle cx="4.5" cy="10" r="1.5"/><circle cx="10" cy="10" r="1.5"/><circle cx="15.5" cy="10" r="1.5"/>
              </svg>
            </span>
            <span className="rail-label">Advanced</span>
          </button>}
          </div>}
          {advancedOpen && advancedItems.length > 0 && createPortal(
            <div ref={advancedMenuRef} id="advanced-menu" className="bot-row-menu rail-advanced-menu" role="menu" aria-label="Advanced"
              style={{left: advancedPos.left, bottom: advancedPos.bottom}}>
              {advancedItems.map(item => <button key={item.id} type="button" role="menuitem"
                aria-current={item.current ? 'page' : undefined}
                onClick={() => { setAdvancedOpen(false); if (item.current) close(true); else item.onOpen(); }}>
                <NavGlyph name={item.glyph}/><span>{item.label}</span>
              </button>)}
            </div>, document.body)}
        </div>
      </aside>

      <main id="overview" className="chat">
        <header className="chat-head"><div className="chat-title"><button id="open-navigation" className="icon mobile-navigation-control" type="button" aria-label="Open navigation" aria-controls="mobile-navigation" aria-expanded="false" aria-haspopup="dialog"><span className="nav-glyph" aria-hidden="true">☰</span><span className="phone-back" aria-hidden="true">‹ Agents</span></button>
          {/* The owner (2026-11-02): no My Work › Agents breadcrumb; the rail already shows the list. The bot's name opens Edit bot. */}
          <span className="avatar small" id="chat-bot-avatar" aria-hidden="true">◇</span><button type="button" id="chat-bot-line" className="chat-bot-name" hidden
            title="Edit this agent" onClick={() => { if (!document.body.classList.contains('room-open')) window.dispatchEvent(new Event('platform:bot-edit')); }}></button>
          {/* ADR 0202 amendment of 2026-10-21: the conversation's title and its Rename control. */}
          {/* The owner (2026-11-03): on a wide screen the conversation title rides in the agent's float. */}
          {shell.chat && phone && <ConversationTitle/>}
          {/* Console v2: on a phone the run strip and the model sit under the bot's name. */}
          <span className="chat-head-sub">{shell.chat && headerControls && <RunStrip/>}{phone && member && <span className="chat-head-model"><ModelPill/></span>}</span></div>
          <div className="chat-meta">{organization && <span className="pill" id="tenant-pill">{organization}</span>}
            <span id="chat-status" role="status">{shell.chat ? 'Connecting to your conversations…' : 'Chat unavailable'}</span>
            {/* Where the header is the control (a room, the split layout), it holds the computer chip too. */}
            {/* Owner, 2026-11-07: the shown agent's running apps, as a count that opens them. */}
            {!phone && headerControls && !roomOpen && <AgentApps/>}
            {!phone && headerControls && filesAvailable && computerChip}
            <a id="conversation-link" className="quiet-link" hidden>Saved link</a>
            {/* The owner (2026-11-02): on a wide screen the model and reach pills share the header's one line. */}
            {/* The owner (2026-11-02): a gear and a word open the agent's computer, routines, skills and settings. */}
            {shell.chat && headerControls && !roomOpen && !assistantOpen && <NewChatButton/>}
            <button id="show-panel" className="icon" type="button" title="Agent settings: computer, routines and skills" aria-label={phone && !simple ? "Agent menu: computer, routines, skills and settings" : simple ? "Show the agent's computer" : 'Agent settings'} onClick={() => simple ? setSimplePanel('computer') : setPanel('panel-shown')}>
              <span className="panel-glyph" aria-hidden="true"><NavIcon name="settings"/>Agent settings</span><span className="phone-dots" aria-hidden="true">•••</span></button></div></header>
        {/* The owner (2026-11-02): the pill opens the panel, and a second click closes it. */}
        {/* The owner (2026-11-03): Full mode floats the agent too; the float holds the agent, the conversation
            title and Simple mode's computer icon, and the idle header hides. */}
        {shell.chat && !phone && <AgentPill open={simple ? !!simplePanel : panel !== 'panel-hidden'}
          onOpen={() => simple ? (simplePanel ? setSimplePanel(null) : openComputer())
            : setPanel(prev => {
              if (prev === 'panel-hidden') return 'panel-shown';
              if (prev === 'panel-shown') return 'panel-hidden';
              const el = document.getElementById('panel');
              const openNow = !!el && el.offsetParent !== null && getComputedStyle(el).visibility !== 'hidden';
              return openNow ? 'panel-hidden' : 'panel-shown';
            })}
          computer={filesAvailable && !headerControls ? computerChip : undefined}>
          <ConversationTitle/>
          {!headerControls && <RunStrip/>}
          {!headerControls && <AgentApps/>}
        </AgentPill>}
        {shell.chat && !phone && !headerControls && <span className="new-chat-float"><NewChatButton/></span>}
        {member && phone && statusPills}
        <section id="bots" className="thread" data-chat-enabled={shell.chat ? 'true' : 'false'} aria-label="Conversation">
          {shell.chat ? <>
            <div id="chat-history" aria-live="polite"></div>
            {shell.assistant_bots && <div id="assistant-bot-side"></div>}
            {(approvalRoutes || shell.mcp_write_approvals) && <section id="write-approvals" data-list-url={approvalRoutes?.list}
              data-decide-url={approvalRoutes?.decide} data-forget-url={approvalRoutes?.forget}
              data-mcp-list-url={shell.mcp_write_approvals?.list} data-mcp-decide-url={shell.mcp_write_approvals?.decide}
              data-mcp-forget-url={shell.mcp_write_approvals?.forget} data-mcp-mark-read-url={shell.mcp_write_approvals?.mark_read}>
              <p id="write-approvals-status" role="status"></p></section>}
            <ChatStarters/>
            <p id="chat-error" className="error" role="alert" hidden></p>
          </> : <p className="muted empty">Chat isn't set up for your company yet. Ask whoever runs Dezk for your company.</p>}
        </section>
        {/* A wide screen has no header pills; a limit warning and a connection notice sit above the composer. */}
        {shell.chat && <PastConversations/>}
        {/* The owner (2026-11-16): on a wide screen the pills and the composer line share one line. */}
        <div className="composer-bar">
          {!phone && <div className="chat-notices">{member && statusPills}<ConnectionNotice/></div>}
          {shell.chat && <ComposerLine/>}
        </div>
        {shell.chat && <div id="chat-composer"></div>}
        {shell.admin_assistant && <div id="assistant-main" className="room-main-column assistant-main" hidden></div>}
        {rails.map(item => <div key={item.id} id={`${item.id}-main`} className="room-main-column assistant-main" hidden></div>)}
        {shell.rooms && <div id="room-main" className="room-main-column" hidden></div>}
        <footer className="visually-hidden">Your computer is shared with your agents. Desktop access and agent work take turns.</footer>
      </main>

      {shell.chat && <Panes state={panes} csrf={csrf} choices={{activity: Boolean(shell.activity), files: filesAvailable, desktop: Boolean(member && desktop.configured && !desktop.locked_down),
        rooms: ((snapshots.rooms as {rooms?: {id: string; name: string; joined?: boolean}[]} | undefined)?.rooms || []).filter(room => room.joined).map(room => ({id: room.id, name: room.name}))}}/>}

      <aside className="panel" id="panel" data-simple-panel={simplePanel} data-panel-view={assistantOpen ? undefined : shownPanelView} aria-label="Cloud computer, routines, skills, and settings">
        <PanelSplitter width={panelWidth} onResize={setPanelWidth}/>
        {/* Console v2: the panel top is the Computer pane's caption row. */}
        <div className="panel-top"><span className="cap panel-cap-computer">Computer</span><span className="cap panel-cap-room">Room</span><button id="expand-screen" className="icon" type="button" title="Expand the screen" aria-label="Expand the screen" onClick={() => setExpanded(true)}>⤢</button>
          <button id="open-settings" className="icon" type="button" title="Agent settings" aria-label="Agent settings" onClick={() => {
            window.dispatchEvent(new CustomEvent('platform:bot-edit'));
            // Already open, the panel still answers: it scrolls into view and takes focus (GUI sweep).
            requestAnimationFrame(() => {
              const pane = document.getElementById('chat-bot-edit');
              pane?.scrollIntoView({block: 'start'});
              pane?.querySelector<HTMLElement>('input:not([type=hidden]), select, textarea, button')?.focus();
            });
          }}>⚙</button>
          {/* The owner (2026-10-28): a plain, labelled Hide button that stays in view while the panel scrolls.
            * A room has no agent tab row, so its panel top holds Hide too (owner, 2026-11-07). */}
          {(!shell.chat && !assistantOpen || roomOpen) && hidePanel}</div>
        {(shell.chat || assistantOpen) && (assistantOpen
          ? <div id="panel-view-switch" className="panel-view-switch assistant-views" role="group" aria-label="Assistant panel views">
            <button type="button" aria-pressed={assistantView === 'about'} aria-controls="assistant-panel-about"
              onClick={() => setAssistantView('about')}>About</button>
            <button type="button" aria-pressed={assistantView === 'routines'} aria-controls="assistant-panel-routines"
              onClick={() => setAssistantView('routines')}>Routines</button>
            <button type="button" aria-pressed={assistantView === 'skills'} aria-controls="assistant-panel-skills"
              onClick={() => setAssistantView('skills')}>Skills</button>
            {hidePanel}
            <PanelTabIndicator active={assistantView}/>
          </div>
          : <div id="panel-view-switch" className="panel-view-switch agent-views" role="group" aria-label="Agent panel views">
            <button type="button" aria-pressed={shownPanelView === 'computer'} aria-controls="computer"
              onClick={() => showPanelView('computer')}>Computer</button>
            <button type="button" aria-pressed={shownPanelView === 'routines'} aria-controls="chat-schedules"
              onClick={() => showPanelView('routines')}>Routines</button>
            <button type="button" aria-pressed={shownPanelView === 'skills'} aria-controls="chat-bot-skills"
              aria-label={skillUpdates ? `Skills, ${skillUpdates === 1 ? '1 skill has' : `${skillUpdates} skills have`} an update` : undefined}
              onClick={() => showPanelView('skills')}>Skills{!!skillUpdates && <span className="setup-badge num" aria-hidden="true">{skillUpdates}</span>}</button>
            <button id="edit-bot-tab" type="button" aria-pressed={shownPanelView === 'edit'} aria-controls="chat-bot-edit"
              onClick={() => window.dispatchEvent(new CustomEvent('platform:bot-edit'))}>Edit agent</button>
            {/* The owner (2026-11-02): Hide is the tab row's last item, so no tab name can run under it. */}
            {hidePanel}
            <PanelTabIndicator active={shownPanelView}/>
          </div>)}
        <section id="computer" className="screen-card"><h2 className="visually-hidden">Your own cloud desktop.</h2>
          <div className={'screen' + (expanded ? ' expanded' : '')} id="screen" onClick={event => {
            if ((event.target as Element).closest('button')) return;
            if (!(document.getElementById('desktop-frame') as HTMLIFrameElement).hidden) setExpanded(!expanded);
          }}>
            <button id="shrink-screen" className="icon shrink" type="button" title="Back to the panel" aria-label="Back to the panel" hidden={!expanded} onClick={() => setExpanded(false)}>×</button>
            {/* The panel's Release computer control sits under the expanded screen; this one
                forwards to it and shows only while it exists (ADR 0110 amendment 2026-10-02). */}
            <button id="release-desktop-expanded" className="secondary release-expanded" type="button" hidden={!expanded}
              onClick={() => { (document.getElementById('release-desktop') as HTMLButtonElement | null)?.click(); setExpanded(false); }}>Release computer</button>
            {/* ADR 0110 (2026-11-14): while an agent browser step holds the input, the strip says so and
                forwards to the panel's Take control, which shows only during the step. */}
            <button id="take-control-expanded" className="secondary take-expanded" type="button" hidden={!expanded}
              onClick={() => (document.getElementById('take-control') as HTMLButtonElement | null)?.click()}>The agent is using the browser · Take control</button>
            <div className="desktop-placeholder" id="desktop-placeholder"><span className="monitor" aria-hidden="true">▤</span>
              <p>{desktop.locked_down ? slotText('desktop.locked-placeholder', LOCKED_DESKTOP) : !desktop.configured ? 'The desktop isn\'t set up for your company yet. Ask whoever runs Dezk for your company.' : 'No desktop is connected in this browser.'}</p></div>
            <iframe id="desktop-frame" title="Your virtual computer desktop" sandbox="allow-scripts" hidden></iframe></div>
          <div id="desktop-clipboard" className="desktop-actions" role="group" aria-label="Computer clipboard" hidden>
            <button id="copy-from-desktop" className="secondary" type="button" disabled>Copy from computer</button>
            <button id="paste-to-desktop" className="secondary" type="button">Paste to computer</button>
            <button id="paste-to-terminal" className="secondary" type="button">Paste to terminal</button>
            <span id="desktop-clipboard-status" className="desktop-clipboard-status" role="status" aria-live="polite" hidden></span></div>
          <div id="desktop-controls-view"></div>
          {member && <details id="manage-computer" className="manage-computer computers-panel" open={manageOpen}
            onToggle={event => setManageOpen((event.currentTarget as HTMLDetailsElement).open)}>
            <summary>Manage computer</summary>
            <CloudComputer csrf={csrf} open={manageOpen} desktop={data.shell.desktop}
              recovery={data.account.vm_recovery_url && data.shell.desktop.configured ? {url: data.account.vm_recovery_url,
                memberId: data.account.memberships.find(item => item.selected)?.id || ''} : null}/>
          </details>}
        </section>
        {shell.rooms && <section id="room-panel" className="room-panel-column" aria-label="Room" hidden></section>}
        {assistantsOn && <>
          <section id="assistant-panel-about" className="assistant-about-panel" aria-label="About"
            hidden={!assistantOpen || assistantView !== 'about'}></section>
          <section id="assistant-panel-routines" className="routines assistant-panel-routines" aria-label="Routines"
            hidden={!assistantOpen || assistantView !== 'routines'}></section>
          <section id="assistant-panel-skills" className="bot-skills-panel assistant-panel-skills" aria-label="Skills"
            hidden={!assistantOpen || assistantView !== 'skills'}></section>
        </>}
        {shell.chat && <>
          <section id="chat-bot-edit" className="bot-edit-panel" aria-label="Edit agent" hidden={shownPanelView !== 'edit'}></section>
          <section id="chat-bot-skills" className="bot-skills-panel" aria-label="Agent skills" hidden={shownPanelView !== 'skills'}><div id="chat-skills-root"></div></section>
          <section id="chat-schedules" className="routines" aria-label="Routines" hidden={shownPanelView !== 'routines'}>
            <div id="chat-schedule-root" hidden={assistantBot}></div>
            {shell.assistant_bots && <div id="assistant-bot-routines" hidden={!assistantBot}></div>}</section>
        </>}
      </aside>

      <div id="drawers">
        <DrawerFrame id="connectors" title="Connections" open={drawer === 'connectors'} onClose={() => close(true)}>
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
        <DrawerFrame id="account" title="Account" open={drawer === 'account'} onClose={() => close(true)}>
          <Account data={data} csrf={csrf} page={accountPage} setPage={setAccountPage}/>
        </DrawerFrame>
        {/* The Shared page (owner, 2026-11-10): a card opens beside the chat, so the page closes first. */}
        {member && <DrawerFrame id="apps" title="Shared" label="Shared" page open={drawer === 'apps'} onClose={() => close(true)}>
          <SharedGallery csrf={csrf} open={drawer === 'apps'} onOpen={pane => { close(); openBeside(pane); }}/>
        </DrawerFrame>}
        {shell.alerts && member && <DrawerFrame id="alerts" title="Alerts" open={drawer === 'alerts'} onClose={() => close(true)}>
          <AlertCenter csrf={csrf} onUnreadChange={setAlertUnread} onOpenConnections={() => setDrawer('connectors')}/>
        </DrawerFrame>}
        {shell.chat && <>
          <DrawerFrame id="chat-bots" title="Add an agent" label="Add an agent" open={drawer === 'chat-bots'} onClose={() => close(true)}>
            <p className="muted">Each agent has its own instructions, conversations, files and routines. Your agents share your cloud computer and its browser, so a site you or any agent is signed into is available to your other agents; give each agent only the connections it needs. An agent shared with you runs on your computer with your accounts; only its owner can change it.</p>
            <div id="bot-editor"></div>
          </DrawerFrame>
        </>}
        {shell.activity && <DrawerFrame id="activity" title="Activity" label="Activity" page crumbs={{group: 'Company'}} open={drawer === 'activity'} onClose={() => close(true)}>
          <div id="activity-view"></div>
        </DrawerFrame>}
        {drawers.map(item => <DrawerFrame key={item.id} id={item.id} title={item.title} label={item.title} page crumbs={{group: 'Company'}} open={drawer === item.id} onClose={() => close(true)}>
          <p className="muted">{item.intro(organization ?? '')}</p>
          <div id={`${item.id}-view`}></div>
        </DrawerFrame>)}
        {shell.settings && <DrawerFrame id="settings" title={peoplePage ? 'People' : 'Admin'} label={peoplePage ? 'People' : 'Admin'} page
          crumbs={{group: 'Company', tab: peoplePage && tab === 'people' ? undefined : shell.company_tab_labels[tab]}} open={drawer === 'settings'} onClose={() => close(true)}>
          {shell.admin_assistant && <button className="secondary simple-only" id="simple-admin-assistant" type="button"
            onClick={() => document.getElementById('admin-assistant-entry')?.click()}>Open Admin assistant</button>}
          {(() => {
            const pages = [
              [peopleTabs.length > 0 && !peoplePage, 'people-button', 'People'],
              [peoplePage, 'settings-button', 'Admin'],
              ...railTabs.filter(item => !shownTabs.includes(item.id)).map(item => [true, `${item.id}-button`, item.title]),
              ...drawers.map(item => [true, `${item.id}-button`, item.title]),
              [shell.activity, 'activity-button', 'Activity'],
            ].filter(([allowed]) => allowed);
            return pages.length > 0 ? <nav className="simple-company-pages simple-only" aria-label="Company pages">
              {pages.map(([, id, label]) =>
                <button key={String(id)} type="button" className="secondary" onClick={() => document.getElementById(String(id))?.click()}>{label}</button>)}
            </nav> : null;
          })()}
          {/* An extension's notice for this drawer (the data of its settings.tab entry). */}
          {settingsNotices.map(([id, text]) => <p key={id} className="notice" id={`${id}-notice`} role="status">{text}</p>)}
          {notices.settings && <p className="muted settings-notice" role="status">{notices.settings}</p>}
          <div className="tabs" role="tablist" ref={settingsTabs}>{shownTabs.map(name => <button key={name} className={'tab' + (name === tab ? ' active' : '')}
            type="button" role="tab" aria-selected={name === tab} aria-controls={`settings-${name}-tab`}
            data-tab={`settings-${name}-tab`} onClick={() => setTab(name)}>{shell.company_tab_labels[name]}{name === 'overview' && <SetupBadge/>}</button>)}</div>
          <section id="settings-overview-tab" className="tab-panel" hidden={tab !== 'overview'}><div id="company-overview-view"></div></section>
          {shell.company_tabs.includes('models') && <section id="settings-models-tab" className="tab-panel" hidden={tab !== 'models'}>
            <div className="model-access-help">
              <p>Register multiple models here. Set one company default, then use People › Groups to give members a choice of models for each agent.</p>
              {shell.company_tabs.includes('groups') && <button type="button" className="secondary small-button" onClick={() => setTab('groups')}>Set group model choices</button>}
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
              {entry.render?.({active: drawer === 'settings' && tab === entry.id, shell} satisfies SettingsTabProps)}</section>)}
          {shell.company_tabs.includes('people') && <section id="settings-people-tab" className="tab-panel" hidden={tab !== 'people'}><div id="company-people-view"></div>
            <Slot name="people.panel" props={{place: 'invitation', account: data.account, csrf} satisfies PeoplePanelProps}/></section>}
          {shell.company_tabs.includes('groups') && <section id="settings-groups-tab" className="tab-panel" hidden={tab !== 'groups'}><div id="company-groups-view"></div></section>}
          {shell.company_tabs.includes('activity') && <section id="settings-activity-tab" className="tab-panel" hidden={tab !== 'activity'}><div id="activity-settings-view"></div></section>}
          {shell.company_tabs.includes('security') && <section id="settings-security-tab" className="tab-panel" hidden={tab !== 'security'}><div id="company-security-view"></div></section>}
        </DrawerFrame>}
        <div className="scrim" id="scrim" hidden={!drawer} onClick={() => close(true)}></div>
      </div>
      <dialog id="mobile-navigation" aria-label="Navigation"></dialog>
    </div>
    <PhoneTabs alerts={Boolean(shell.alerts && member)} unread={alertUnread} onAlerts={() => open('alerts')}
      activity={Boolean(shell.activity)} onActivity={() => open('activity')}
      account={{name, csrf, logoutUrl: data.account.logout_url,
        // The role text already names Activity viewer when the member holds it.
        detail: [organization, member?.role, shell.activity && !/activity viewer/i.test(member?.role || '') && 'Activity viewer'].filter(Boolean).join(' · ') || data.account.email}}/>
    <AboutDialog about={data.about}/>
    <div id="session-recovery-view"></div>
    <div id="session-warning-view"></div>
  </>;
}

function desktopNote(shell: Bootstrap['shell']) {
  const desktop = shell.desktop;
  return desktop.locked_down ? slotText('desktop.locked-note', LOCKED_DESKTOP)
    : !desktop.configured ? 'The desktop isn\'t set up for your company yet. Ask whoever runs Dezk for your company.'
    : desktop.renewable ? 'Sessions last up to 30 minutes and end after five minutes idle.'
    : 'Desktop sessions here last 30 seconds.';
}

export function startApp(container: HTMLElement, options: Options) {
  const root: Root = createRoot(container);
  async function load() {
    root.render(<p className="muted" role="status">Loading your workspace…</p>);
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
    applyAppearance(data.member?.appearance?.theme || 'graphite',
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
  void load();
}
