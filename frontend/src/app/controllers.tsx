/* Imperative controller/island mounting, activity view polling, and slash-command registration for app.tsx. */
import {useEffect, useLayoutEffect, useRef, type MutableRefObject} from 'react';
import {mountActivitySettings} from '../activity-settings';
import {mountActivityView} from '../activity-view';
import {mountAssistantShell} from '../admin-assistant';
import type {AccountPage, Bootstrap, ModelSelectionDetail} from '../app-types';
import {mountAssistantBots} from '../assistant-bots';
import {mountSessionRecovery} from '../auth';
import {CommandRefused, done, setCommandHandler} from '../chat-commands';
import {startChat} from '../chat-controller';
import {watchChatStatus} from '../chat-status';
import {mountCompany} from '../company';
import {mountCompanyPlugins} from '../company-plugins';
import {startComputerAfterSignIn} from '../computer-state';
import {LOCKED_DESKTOP} from '../computers';
import {mountConnections} from '../connections';
import {mountConnectorCatalog} from '../connector-catalog';
import {checkQuery, searchConversations, SearchRefused} from '../conversation-search';
import {bufferDeferredEvent, clearDeferredEvents} from '../deferred-events';
import {startDesktop} from '../desktop-controller';
import {mountGroups} from '../groups';
import {rememberSignIn} from '../last-sign-in';
import {NO_WORKING_MODEL, OPEN_MODEL_PICKER} from '../model-pill';
import {mountModelsPage} from '../model-setup';
import {wireMobileNavigation} from '../navigation';
import {mountNetwork} from '../network';
import {readActivity} from '../panes';
import {railFolded, setRailFlyout, setRailView, type RailView} from '../rail-sections';
import {mountRoomShell} from '../rooms';
import type {Drawer, Tab} from '../route';
import {mountSecurity} from '../security';
import {mountSessionWarning} from '../session-warning';
import {slotText} from '../slots';
import {mountVoiceSettings} from '../voice-settings';
import {desktopNote, isNonBotView, PEOPLE_TABS, type ExtensionPage, type Options, type ResolvedDrawer, type ResolvedRail} from './shell';

function ModelSelectionDetails({detail}: {detail: ModelSelectionDetail}) {
  return <details><summary>Technical details</summary>{detail.default
    ? <><p className="eyebrow">CURRENT SELECTION</p><p className="muted" id="model-selection-default">{detail.text}</p></>
    : <><p className="eyebrow">CURRENT SELECTION · REVISION {detail.revision}</p><table className="audit-table"><tbody>
      <tr><th>Transport</th><td>{detail.transport}</td></tr>
      <tr><th>Selected</th><td>{detail.selected_at} by {detail.selected_by}</td></tr></tbody></table></>}
  </details>;
}

// ADR 0178: the activity view polls only while its page is open.
export function useActivityView(drawer: Drawer | null) {
  useEffect(() => {
    const root = drawer === 'activity' ? document.getElementById('activity-view') : null;
    if (!root) return;
    const view = mountActivityView(root, readActivity, (onData, signal) => {
      const stream = window.platformActivityStream;
      if (!stream) return Promise.reject(new Error('Chat access is unavailable.'));
      return stream(onData, signal);
    });
    return () => view.clear();
  }, [drawer]);
}

export type MountControllersParams = {
  data: Bootstrap;
  options: Options;
  canOpenDesktop: boolean;
  drawers: ResolvedDrawer[];
  rails: ResolvedRail[];
  drawer: Drawer | null;
  tab: Tab;
  onSetTab: (tab: Tab) => void;
  onOpen: (drawer: Drawer) => void;
  onSetExpanded: (expanded: boolean) => void;
};

// The controllers and live shells start once on boot; hidden settings/admin/connections drawer islands
// mount on first activation so initial boot avoids 12+ unnecessary React trees and DOM nodes.
export function useMountControllers({
  data, options, canOpenDesktop, drawers, rails, drawer, tab, onSetTab, onOpen, onSetExpanded,
}: MountControllersParams) {
  const started = useRef(false);
  const clearedRef = useRef(false);
  const prevDrawerRef = useRef<Drawer | null>(null);
  const mounted = useRef(new Set<string>());
  const viewsRef = useRef<{clear?: () => void}[]>([]);
  const paramsRef = useRef({data, options, drawers, onSetTab, onOpen});
  paramsRef.current = {data, options, drawers, onSetTab, onOpen};
  useLayoutEffect(() => {
    if (started.current) return;
    started.current = true;
    const {shell, member, snapshots} = data;
    const csrf = options.csrf;
    const desktop = shell.desktop;
    const byId = (id: string) => document.getElementById(id);
    const views = viewsRef.current;
    const recovery = byId('session-recovery-view');
    if (recovery) window.platformSessionRecovery = mountSessionRecovery(recovery, options.loginUrl);
    // Warn before an idle sign-out and before the maximum session length.
    const warning = byId('session-warning-view');
    if (warning) views.push(mountSessionWarning(warning));
    // The status line shows only when the chat is not healthy (the owner, 2026-10-22).
    const statusLine = byId('chat-status');
    if (statusLine) watchChatStatus(statusLine);
    // When the person chose it on the sign-in page, that page offers this way of signing in next time, on this
    // device only.
    const {sign_in_method: method, email} = data.account;
    rememberSignIn(method, email, options.loginUrl);
    // Start the member's computer after a fresh sign-in. The chip shows its progress or refusal;
    // the start opens no desktop, and the edge checks the start as it does a click on the chip.
    if (data.start_computer) void startComputerAfterSignIn();
    if (shell.chat) {
      const status = byId('chat-status')!, error = byId('chat-error')!, botLine = byId('chat-bot-line')!;
      const chat = startChat({
        history: byId('chat-history')!, composer: byId('chat-composer')!, schedules: byId('chat-schedule-root'), jobs: byId('chat-job-root'),
        skills: byId('chat-skills-root'),
        openSkills: () => window.dispatchEvent(new CustomEvent('platform:bot-skills')), openComputers: member ? () => window.dispatchEvent(new CustomEvent('platform:manage-computer')) : undefined, botsSection: byId('chat-bots'), csrf, assistantBots: Boolean(shell.assistant_bots),
        computerSetup: member?.computer_setup,
        templateSkills: member?.appearance?.template_skills_url ? {done: member.appearance.template_skills_done ?? [], url: member.appearance.template_skills_url} : undefined,
        gettingStarted: member?.appearance?.getting_started_url ? {due: member.appearance.getting_started_due === true, url: member.appearance.getting_started_url} : undefined,
        openModelKeys: shell.settings && shell.company_tabs.includes('models')
          ? () => { window.dispatchEvent(new Event('platform:model-keys')); onSetTab('models'); onOpen('settings'); } : undefined,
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
      expandScreen: on => onSetExpanded(on),
    });
    if (shell.admin_assistant && byId('assistant-rail') && byId('assistant-main'))
      views.push(mountAssistantShell({rail: byId('assistant-rail')!, main: byId('assistant-main')!, shell}));
    // ADR 0209 phase 2: the page relays the assistant bots' answered calls and shows their cards.
    if (shell.assistant_bots) views.push(mountAssistantBots(byId('assistant-bot-side')));
    for (const item of rails) if (byId(`${item.id}-rail`) && byId(`${item.id}-main`))
      views.push(item.mount({rail: byId(`${item.id}-rail`)!, main: byId(`${item.id}-main`)!}));
    if (snapshots.rooms && byId('room-rail') && byId('room-main') && byId('room-panel'))
      views.push(mountRoomShell({rail: byId('room-rail')!, main: byId('room-main')!, panel: byId('room-panel')!}, snapshots.rooms as Parameters<typeof mountRoomShell>[1], csrf));
    wireMobileNavigation();
  }, []);

  useEffect(() => {
    const onSecurityOpenCard = (event: Event) => bufferDeferredEvent('security-open-card', (event as CustomEvent).detail);
    const onModelKeys = () => bufferDeferredEvent('platform:model-keys');
    const onManagedAiSetup = (event: Event) => bufferDeferredEvent('platform:managed-ai-setup', (event as CustomEvent).detail);
    const onPolicyChanged = () => bufferDeferredEvent('company-policy-changed');
    const onConnectorChanged = () => bufferDeferredEvent('platform:connector-changed');
    const onModelsChanged = () => bufferDeferredEvent('platform:models-changed');
    const onVoiceChanged = () => bufferDeferredEvent('platform:voice-changed');
    window.addEventListener('security-open-card', onSecurityOpenCard);
    window.addEventListener('platform:model-keys', onModelKeys);
    window.addEventListener('platform:managed-ai-setup', onManagedAiSetup);
    window.addEventListener('company-policy-changed', onPolicyChanged);
    window.addEventListener('platform:connector-changed', onConnectorChanged);
    window.addEventListener('platform:models-changed', onModelsChanged);
    window.addEventListener('platform:voice-changed', onVoiceChanged);
    const onSignedOut = () => {
      if (clearedRef.current) return;
      clearedRef.current = true;
      clearDeferredEvents();
      for (const view of viewsRef.current) view.clear?.();
      paramsRef.current.data.snapshots = {};
      for (const input of document.querySelectorAll<HTMLInputElement>('#settings input[type=password]')) input.value = '';
    };
    window.addEventListener('platform-signed-out', onSignedOut);
    return () => {
      window.removeEventListener('security-open-card', onSecurityOpenCard);
      window.removeEventListener('platform:model-keys', onModelKeys);
      window.removeEventListener('platform:managed-ai-setup', onManagedAiSetup);
      window.removeEventListener('company-policy-changed', onPolicyChanged);
      window.removeEventListener('platform:connector-changed', onConnectorChanged);
      window.removeEventListener('platform:models-changed', onModelsChanged);
      window.removeEventListener('platform:voice-changed', onVoiceChanged);
      window.removeEventListener('platform-signed-out', onSignedOut);
    };
  }, []);

  useLayoutEffect(() => {
    if (clearedRef.current) { prevDrawerRef.current = drawer; return; }
    const {data: d, options: opts, drawers: resolvedDrawers} = paramsRef.current;
    const {shell, member, snapshots} = d;
    const csrf = opts.csrf;
    const organization = member?.organization;
    const byId = (id: string) => document.getElementById(id);
    const once = (key: string) => {
      if (mounted.current.has(key)) return false;
      mounted.current.add(key);
      return true;
    };
    const mountIsland = <T,>(key: string, name: string, id: string, mount: (root: HTMLElement, value: T, csrf: string) => {clear?: () => void}) => {
      const root = byId(id), snapshot = snapshots[name];
      if (snapshot && root && once(key)) viewsRef.current.push(mount(root, snapshot as T, csrf));
    };

    if (drawer === 'connectors' && snapshots.connections && byId('connections-view') && once('connections')) {
      const view = mountConnections(byId('connections-view')!, snapshots.connections as Parameters<typeof mountConnections>[1], csrf);
      const connectors = byId('connectors')!;
      const observer = new MutationObserver(() => { if (connectors.hidden) view.reset(); else void view.refresh(); });
      if (!connectors.hidden) void view.refresh();
      observer.observe(connectors, {attributes: true, attributeFilter: ['hidden']});
      window.addEventListener('pagehide', () => view.reset());
      viewsRef.current.push({clear: () => { observer.disconnect(); view.clear(); }});
    }
    for (const item of resolvedDrawers) {
      if (drawer === item.id) {
        if (byId(`${item.id}-view`) && once(`drawer:${item.id}`)) {
          viewsRef.current.push(item.mount(byId(`${item.id}-view`)!, shell));
        }
        if (prevDrawerRef.current !== item.id) item.onOpen?.();
      }
    }
    if (drawer === 'settings') {
      if ((tab === 'overview' || PEOPLE_TABS.includes(tab)) && snapshots.company && byId('company-overview-view') && once('company')) {
        viewsRef.current.push(mountCompany(byId('company-overview-view')!, byId('company-people-view'), snapshots.company as Parameters<typeof mountCompany>[2], csrf));
      }
      if (tab === 'models' && snapshots.models && byId('model-setup-view') && once('models')) {
        const models = snapshots.models as Parameters<typeof mountModelsPage>[1]['models'];
        const setup = snapshots.model_setup as Parameters<typeof mountModelsPage>[1]['setup'];
        const unavailable = shell.model_selection_available === false, chosen = !!models.selected;
        viewsRef.current.push(mountModelsPage(byId('model-setup-view')!, {models, setup,
          savedStatus: {text: shell.models_current_label || 'No model selected', tone: unavailable || !chosen ? 'warn' : 'ok'},
          saved: <section className="model-current" aria-label="Saved company default">
            <p className="muted">Choose the fallback model for {organization}. Groups can set another default. Members with a choice can select another allowed model for each agent.</p>
            <p className="model-review" id="model-review-current"><strong>Review model:</strong> {shell.models_review_label
              ? `${shell.models_review_label}. It checks agent commands and connector actions; a security administrator changes it in People › Groups.`
              : 'None selected. A security administrator chooses one in People › Groups.'}</p>
            {unavailable && <p id="model-selection-unavailable" className="model-choice-warning" role="status">The saved company default is unavailable. Choose an available model for agents that follow this default.</p>}
            {shell.model_selection_detail && <ModelSelectionDetails detail={shell.model_selection_detail}/>}</section>}, csrf));
      }
      if (tab === 'connectors') mountIsland('connector_catalog', 'connector_catalog', 'connector-catalog-view', mountConnectorCatalog);
      if (tab === 'skills') mountIsland('company_plugins', 'company_plugins', 'company-plugins-view', mountCompanyPlugins);
      if (tab === 'network') mountIsland('network', 'network', 'network-view', mountNetwork);
      if (tab === 'groups') mountIsland('groups', 'groups', 'company-groups-view', mountGroups);
      if (tab === 'security') mountIsland('security', 'security', 'company-security-view', mountSecurity);
      if (tab === 'activity') mountIsland('activity', 'activity', 'activity-settings-view', mountActivitySettings);
      if (tab === 'voice') mountIsland('voice', 'voice', 'voice-settings-view', mountVoiceSettings);
    }
    prevDrawerRef.current = drawer;
  }, [drawer, tab]);
}

export type ChatCommandsParams = {
  shell: Bootstrap['shell'];
  member: Bootstrap['member'];
  simple: boolean;
  phone: boolean;
  menuFolds: boolean;
  filesAvailable: boolean;
  commandPages: ExtensionPage[];
  opener: MutableRefObject<Element | null>;
  openFiles: () => void;
  openComputer: (pulse?: boolean) => void;
  crumbList: (view: RailView) => void;
  setAccountPage: (page: AccountPage | null) => void;
  setDrawer: (drawer: Drawer | null) => void;
};

// ADR 0202: the commands whose controls this page owns. Each does what its control does.
export function useChatCommands(params: ChatCommandsParams) {
  const {shell, commandPages} = params;
  const paramsRef = useRef(params);
  paramsRef.current = params;
  const commandNamesKey = commandPages.map(page => page.command!.name).join('\0');
  useEffect(() => {
    if (!shell.chat) return;
    const inRoom = () => document.body.classList.contains('room-open');
    const fullOnly = (what: string) => new CommandRefused(`${what} are in the full layout. Choose Full in Account, Appearance.`);
    setCommandHandler('files', () => {
      if (!paramsRef.current.filesAvailable) throw new CommandRefused('Files are not available for your account.');
      paramsRef.current.openFiles();
      return 'Files are open.';
    });
    setCommandHandler('computer', () => {
      if (inRoom()) throw new CommandRefused('Close the room to open the computer.');
      if (document.body.classList.contains('assistant-open')) throw new CommandRefused('This assistant does not use a computer.');
      const desktop = paramsRef.current.shell.desktop;
      if (desktop.locked_down) throw new CommandRefused(slotText('desktop.locked-note', LOCKED_DESKTOP));
      if (!desktop.configured) throw new CommandRefused("The desktop isn't set up for your company yet. Ask whoever runs Dezk for your company.");
      if (!desktop.provisioned) throw new CommandRefused('Your computer is not set up yet.');
      paramsRef.current.openComputer(true);
      return done('');
    });
    setCommandHandler('settings', () => {
      if (inRoom()) throw new CommandRefused('Close the room to edit an agent.');
      if (isNonBotView()) throw new CommandRefused('Close the assistant to edit an agent.');
      window.dispatchEvent(new CustomEvent('platform:bot-edit'));
      requestAnimationFrame(() => {
        const pane = document.getElementById('chat-bot-edit');
        pane?.querySelector<HTMLElement>('input:not([type=hidden]), select, textarea, button')?.focus();
      });
      return 'Agent settings are open.';
    });
    setCommandHandler('model', () => {
      if (paramsRef.current.simple) throw fullOnly('Model choices');
      const detail = {opened: false, missing: false};
      window.dispatchEvent(new CustomEvent(OPEN_MODEL_PICKER, {detail}));
      if (!detail.opened && detail.missing) throw new CommandRefused(NO_WORKING_MODEL);
      if (!detail.opened) throw new CommandRefused('There is no other model to choose for this agent.');
      return 'The model choice is open.';
    });
    // The chat commands of an extension's Account pages: each opens its page.
    for (const page of paramsRef.current.commandPages) setCommandHandler(page.command!.name, () => {
      const {member, opener, setAccountPage, setDrawer} = paramsRef.current;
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
      if (paramsRef.current.menuFolds && railFolded()) setRailFlyout(true); else document.getElementById('open-navigation')?.click();
      try { return await searchConversations(text, {announce: false}); }
      catch (error) { throw new CommandRefused(error instanceof SearchRefused ? error.message : 'The search did not work. Try again in a moment.'); }
    });
    setCommandHandler('room', () => {
      const {shell: s, crumbList, phone} = paramsRef.current;
      if (!s.rooms) throw new CommandRefused('Rooms are not available for your company.');
      crumbList('rooms');
      if (phone) document.getElementById('open-navigation')?.click();
      return 'Your rooms are shown.';
    });
    const names = commandNamesKey ? commandNamesKey.split('\0') : [];
    return () => { for (const command of ['files', 'computer', 'settings', 'model', 'search', 'room', ...names]) setCommandHandler(command, null); };
  }, [shell.chat, commandNamesKey]);
}
