import type {ReactNode} from 'react';
import type {NavIconDrawn, NavIconName} from './nav-icons';
import type {Tab} from './route';
import type {Proposal} from './approval-card';
import type {Offered} from './slots';
import type {ActivityNotice} from './activity-settings';
import type {BrowserVoices} from './read-aloud';
import type {InterfaceMode} from './interface-mode';
import type {About} from './about';
import type {AnnouncementConfig} from './announcements';
import type {SignInMethod} from './last-sign-in';
import type {PageLinkPolicy} from './page-links';

/* The saved model selection's "Technical details", as the template page draws them (step 4a). */
export type ModelSelectionDetail = {default: true; text: string; revision: number | null}
  | {default: false; revision: number; transport: string; selected_at: string; selected_by: string};

// The closed text sizes (percent of the browser text size), font styles, and colour schemes the server accepts.
export type TextSize = 90 | 100 | 110 | 125 | 140;
export type FontStyle = 'condensed' | 'standard' | 'system';
export type Theme = 'dark' | 'light' | 'graphite' | 'daylight' | 'paper' | 'sage' | 'dusk' | 'contrast';

// An extension's pages (slot account.page) follow Notifications.
export type AccountPage = 'appearance' | 'notifications' | 'read-aloud' | 'privacy' | 'announcements' | 'help' | (string & {});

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
/** Sidebar section group for Admin modal navigation. */
export type AdminNavGroup = 'workspace' | 'people' | 'tools' | 'security';
/** The optional data of a `settings.tab` entry: a notice that the Admin modal shows above its panels, or none. With `rail`,
 * the tab is a Company page with its own rail button (#ID-button) after People; Admin does not count it as its own. */
export type SettingsTabData = {
  notice?: (data: Bootstrap) => string | null | undefined;
  rail?: {title: string; glyph: NavIconName | NavIconDrawn};
  icon?: NavIconName | NavIconDrawn;
  group?: AdminNavGroup;
  keywords?: string;
};
/** The optional data of an `approval.card` entry: the routes of the extension's own approval list, or none, and the
 * body of a decision of its proposal (else {nonce, revision, approved, remember}). */
export type ApprovalListData = {routes?: (shell: Shell) => {list: string; decide: string; forget: string} | null | undefined;
  decision?: (proposal: Proposal, approved: boolean, remember: boolean) => unknown};
/** `account.page`: an Account page ID with its row name and the old section names that open it, after Notifications.
 * `tab` also makes it a tab of the Connections drawer. `keep` holds its content while it is closed. `menu` adds it to the
 * account menu. `command` adds a chat command that opens it. `drawers` are old drawer names that open it. Other entries
 * give a row value (`value`), a part of the identity block, or the new places of old sections (`moved`). */
export type AccountPageEntry = {name: string; sections: string[]; shown: (shell: Shell) => boolean; icon?: NavIconName | NavIconDrawn;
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
    pages?: boolean; page_links?: PageLinkPolicy | null; page_publishing?: boolean; file_sharing?: boolean;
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
    voice?: {browser_voices: BrowserVoices; dictation?: boolean; dictation_engine?: 'off' | 'provider' | 'local';
      provider_voice?: boolean; voice_name?: string; voice_choices?: string[]; wake_word?: boolean;
      streaming_dictation?: boolean};
  };
  // docs/editions.md (amendment of 2026-11-26): a web extension adds its own entries to the account, shell and notices parts
  // (tenancy.bootstrap_view.extended); only its modules read them.
  notices: {connector: string | null; settings: string | null; network: string | null; connector_result: unknown; rooms?: string | null};
  snapshots: Record<string, unknown>;
};
