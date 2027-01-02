/* Main chat column: header, agent float, conversation thread, starters, composer host, and assistant/room hosts. */
import {memo, useEffect, useState, type ReactNode} from 'react';
import {adminOnboardingGreeting, adminOnboardingStarter, adminStarters, canSetupCompany, useAdminAssistantMeta} from '../admin-assistant';
import {AgentPill} from '../agent-pill';
import type {Bootstrap} from '../app-types';
import {GETTING_STARTED_GREETING, GETTING_STARTED_TOPICS, isGettingStarted} from '../bot-presets';
import {AgentApps} from '../bots';
import {ConversationArtifacts} from '../conversation-artifacts';
import {ConnectionNotice} from '../chat-notices';
import {ComposerLine} from '../composer-line';
import {ConversationTitle, useConversationTitle} from '../conversation-title';
import {StarButton} from '../library-store';
import {NavIcon} from '../nav-icons';
import {PastConversations} from '../past-conversations';
import {RegionBoundary} from '../region-boundary';
import {RunStrip} from '../run-strip';
import {slotText} from '../slots';
import {isNonBotView, skillUpdatePhrase, useListedBots, type AgentSection, type ResolvedRail} from './shell';

/* docs/editions.md: the open starting questions need only the web and the member's files. An extension gives its
 * own question in the place of each one, as the `text` entries `chat.starter-N` and `chat.starter-N.prompt`. */
const STARTERS: [string, string][] = [
  ['A web page to summarize', 'Read the web page that I give you and summarize it with source citations.'],
  ['A file to review', 'Find a recent file in my Files that I should review, read it, and summarize it with source citations.'],
  ['Plan my week', 'Help me plan my week. Ask what I must get done, then make a to-do list with the most important items first.'],
  ['Create a visual artifact', 'Create an interactive visual artifact or diagram comparing our options side by side.'],
];
const starters = (): [string, string][] => STARTERS.map(([label, prompt], index) =>
  [slotText(`chat.starter-${index + 1}`, label), slotText(`chat.starter-${index + 1}.prompt`, prompt)]);

/* An empty conversation offers starting questions. Getting Started greets the member and
 * offers Dezk topics instead; a chip puts its question in the message box (the click handler is on the section). */
function ChatStarters() {
  const listed = useListedBots();
  const current = listed.bots.find(bot => bot.id === listed.current);
  const adminAreas = useAdminAssistantMeta().areas;
  const isAdmin = current?.kind === 'admin_assistant';
  const showOnboarding = isAdmin && canSetupCompany(adminAreas);
  const guide = isGettingStarted(current);
  const items: readonly (readonly [string, string])[] = isAdmin
    ? [...(showOnboarding ? [adminOnboardingStarter()] : []),
      ['What can I do?', 'What can I do here with my current roles?'],
      ...adminStarters().filter(s => adminAreas.includes(s.area)).map((s): [string, string] => [s.label, s.prompt])]
    : guide ? GETTING_STARTED_TOPICS : starters();
  return <section id="chat-starters" className={'chat-starters' + (guide || showOnboarding ? ' chat-greeting' : '')} aria-labelledby="chat-starters-title">
    {(guide || showOnboarding) && <p className="chat-greeting-text">{guide ? GETTING_STARTED_GREETING : adminOnboardingGreeting()}</p>}
    <h3 id="chat-starters-title">{guide ? 'Topics' : 'Try a starting question'}</h3>
    <div>{items.map(([label, prompt], index) =>
      <button key={label} className={'chip' + (showOnboarding && index === 0 ? ' chip-primary' : '')} type="button" data-prompt={prompt}>{label}</button>)}</div></section>;
}

function NoModelNotice({available, onOpenModels}: {available: boolean | null; onOpenModels?: () => void}) {
  const unavailable = available === false;
  return <section id="chat-no-model" className="chat-no-model" aria-labelledby="chat-no-model-title">
    <h3 id="chat-no-model-title">{unavailable ? 'Company model is unavailable' : onOpenModels ? 'Add a model to start chatting' : 'No AI model is set up yet'}</h3>
    <p>{onOpenModels
      ? unavailable
        ? 'The saved company default model is currently unavailable. Choose an available model in Admin → Models.'
        : 'Your company does not have an active AI model yet. Choose or register a model in Admin → Models to start using agents.'
      : 'Ask a company administrator to choose a model in Admin → Models before starting a chat.'}</p>
    {onOpenModels && <button type="button" className="primary" onClick={onOpenModels}>Open Admin → Models</button>}
  </section>;
}

function ChatStarButton() {
  const titleState = useConversationTitle();
  const listed = useListedBots();
  const current = listed.bots.find(bot => bot.id === listed.current);
  if (!titleState.conversation) return null;
  const label = (titleState.title || current?.name || 'Conversation').trim();
  return <StarButton kind="chat" title={label}
    metadata={{conversation: titleState.conversation, ...(current ? {bot: current.id, bot_name: current.name} : {})}}/>;
}

/* A crash in a small part of the stage leaves the conversation and the message box, which are roots of their own, in the page. */
const Part = ({name, children}: {name: string; children: ReactNode}) => <RegionBoundary name={name} className="floating">{children}</RegionBoundary>;

export type ChatStageProps = {
  shell: Bootstrap['shell'];
  member: Bootstrap['member'];
  organization: string | undefined;
  phone: boolean;
  simple: boolean;
  agentSettingsOpen: boolean;
  drawerOpen: boolean;
  roomOpen: boolean;
  assistantOpen: boolean;
  extensionAssistantOpen?: boolean;
  headerControls: boolean;
  showComputer: boolean;
  computerChip: ReactNode;
  skillUpdates: number;
  statusPills: ReactNode;
  approvalRoutes: {list: string; decide: string; forget: string} | null | undefined;
  rails: ResolvedRail[];
  onShowPanel: () => void;
  onOpenModels?: () => void;
  onOpenAgentSettings: (section?: AgentSection, nextOpener?: Element | null) => void;
  onToggleAgentSettings: (nextOpener?: Element | null) => void;
};

export const ChatStage = memo(function ChatStage({
  shell, member, organization, phone, simple, agentSettingsOpen, drawerOpen, roomOpen, assistantOpen, extensionAssistantOpen = false,
  headerControls, showComputer, computerChip, skillUpdates, statusPills, approvalRoutes, rails,
  onShowPanel, onOpenModels, onOpenAgentSettings, onToggleAgentSettings,
}: ChatStageProps) {
  const [modelAvailable, setModelAvailable] = useState<boolean | null>(shell.model_selection_available);
  useEffect(() => {
    setModelAvailable(shell.model_selection_available);
  }, [shell.model_selection_available]);
  useEffect(() => {
    let alive = true;
    let serial = 0;
    const refresh = () => {
      const req = ++serial;
      fetch('/api/bootstrap', {credentials: 'same-origin'})
        .then(response => response.ok ? response.json() : null)
        .then(fresh => {
          if (!alive || req !== serial || !fresh?.shell) return;
          const next = fresh.shell.model_selection_available;
          if (typeof next === 'boolean' || next === null) setModelAvailable(next);
        })
        .catch(() => {});
    };
    window.addEventListener('platform:models-changed', refresh);
    return () => { alive = false; window.removeEventListener('platform:models-changed', refresh); };
  }, []);
  const nonBotPanel = roomOpen || assistantOpen || extensionAssistantOpen;
  const showUpdates = shell.chat && !nonBotPanel ? skillUpdates : 0;
  const updateSuffix = skillUpdatePhrase(showUpdates);
  return <main id="overview" className="chat">
    <header className="chat-head"><button id="open-navigation" className="icon mobile-navigation-control" type="button" aria-label="Open navigation" aria-controls="mobile-navigation" aria-expanded="false" aria-haspopup="dialog"><span className="nav-glyph" aria-hidden="true">☰</span><span className="phone-back" aria-hidden="true">‹ Agents</span></button><div className="chat-title">
      {/* The owner (2026-11-02): no My Work › Agents breadcrumb; the rail already shows the list. The bot's name opens Edit bot. */}
      <span className="avatar small" id="chat-bot-avatar" aria-hidden="true">◇</span><button type="button" id="chat-bot-line" className="chat-bot-name" hidden
        title={roomOpen ? 'Room settings' : nonBotPanel ? undefined : 'Edit this agent'} style={nonBotPanel && !roomOpen ? {cursor: 'default'} : undefined}
        onClick={event => {
          if (roomOpen) { window.dispatchEvent(new CustomEvent('platform:room-settings', {detail: {opener: event.currentTarget}})); return; }
          if (!isNonBotView()) window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {opener: event.currentTarget}}));
        }}></button>
      {/* ADR 0202 amendment of 2026-10-21: the conversation's title and its Rename control. */}
      {/* The owner (2026-11-03): on a wide screen the conversation title rides in the agent's float. */}
      <Part name="The chat header">{shell.chat && phone && <ConversationTitle/>}</Part>
      {/* Console v2: on a phone the run strip sits under the bot's name. */}
      <span className="chat-head-sub"><Part name="The chat header">{shell.chat && headerControls && <RunStrip/>}</Part></span></div>
      <div className="chat-meta">{organization && <span className="pill" id="tenant-pill">{organization}</span>}
        <span id="chat-status" role="status">{shell.chat ? 'Connecting to your conversations…' : 'Chat unavailable'}</span>
        {/* Where the header is the control (a room, the split layout), it holds the computer chip too. */}
        {/* Owner, 2026-11-07: the shown agent's running apps, as a count that opens them. */}
        <Part name="The chat header">
          {!phone && headerControls && !roomOpen && <ChatStarButton/>}
          {!phone && headerControls && !roomOpen && <AgentApps/>}
          {!phone && headerControls && !roomOpen && <ConversationArtifacts/>}
          {!phone && headerControls && showComputer && computerChip}
        </Part>
        <a id="conversation-link" className="quiet-link" hidden>Saved link</a>
        {/* The owner (2026-11-02): on a wide screen the model and reach pills share the header's one line. */}
        {/* The owner (2026-11-02): a gear and a word open the Agent settings modal (or the side panel for rooms/assistants). */}
        <button id="show-panel" className="icon" type="button"
          title={roomOpen ? 'Room settings' : (assistantOpen || extensionAssistantOpen) ? 'Show assistant panel' : !shell.chat ? 'Show cloud computer' : 'Agent settings: edit, routines and skills'}
          aria-label={roomOpen ? 'Room settings' : (assistantOpen || extensionAssistantOpen) ? 'Show assistant panel' : !shell.chat ? 'Show cloud computer' : (phone && !simple ? 'Agent menu: routines, skills and settings' : 'Agent settings') + updateSuffix}
          onClick={event => {
            if (roomOpen) { window.dispatchEvent(new CustomEvent('platform:room-settings', {detail: {opener: event.currentTarget}})); return; }
            if (nonBotPanel || !shell.chat) onShowPanel(); else onOpenAgentSettings('edit', event.currentTarget);
          }}>
          <span className="panel-glyph" aria-hidden="true"><NavIcon name={roomOpen ? 'rooms' : (assistantOpen || extensionAssistantOpen) ? 'bots' : !shell.chat ? 'computers' : 'settings'}/>{roomOpen ? 'Room settings' : (assistantOpen || extensionAssistantOpen) ? 'Assistant' : !shell.chat ? 'Computer' : 'Agent settings'}{!!showUpdates && <span className="setup-badge num">{showUpdates}</span>}</span>
          <span className="phone-dots" aria-hidden="true">•••{!!showUpdates && <span className="setup-badge num">{showUpdates}</span>}</span></button></div></header>
    {/* The owner (2026-11-02): the pill opens the agent settings modal, and a second click closes it. */}
    {/* The owner (2026-11-03): Full mode floats the agent too; the float holds the agent, the conversation
        title and Simple mode's computer icon, and the idle header hides. */}
    <Part name="The chat header">{shell.chat && !phone && <AgentPill open={agentSettingsOpen} skillUpdates={showUpdates}
      onOpen={onToggleAgentSettings}
      computer={showComputer && !headerControls ? computerChip : undefined}>
      <ConversationTitle/>
      {!headerControls && !nonBotPanel && <ChatStarButton/>}
      {!headerControls && <RunStrip/>}
      {!headerControls && <AgentApps/>}
      {!headerControls && <ConversationArtifacts/>}
    </AgentPill>}</Part>
    {shell.chat && !phone && !headerControls && <span className="new-chat-float">
      <button id="chat-agent-settings" type="button" className="icon new-chat-button"
        title="Agent settings" aria-label={'Agent settings' + updateSuffix}
        aria-expanded={agentSettingsOpen} aria-controls="agent-settings"
        onClick={event => onToggleAgentSettings(event.currentTarget)}>
        <NavIcon name="settings"/>
      </button>
    </span>}
    <Part name="The status line">{member && phone && statusPills}</Part>
    <section id="bots" className={'thread' + (drawerOpen ? ' drawer-open' : '')} data-chat-enabled={shell.chat ? 'true' : 'false'} aria-label="Conversation">
      {shell.chat ? <>
        {shell.assistant_bots && <div id="assistant-bot-top"></div>}
        <div id="chat-history" aria-live="polite"></div>
        {shell.assistant_bots && <div id="assistant-bot-side"></div>}
        {(approvalRoutes || shell.mcp_write_approvals) && <section id="write-approvals" data-list-url={approvalRoutes?.list}
          data-decide-url={approvalRoutes?.decide} data-forget-url={approvalRoutes?.forget}
          data-mcp-list-url={shell.mcp_write_approvals?.list} data-mcp-decide-url={shell.mcp_write_approvals?.decide}
          data-mcp-forget-url={shell.mcp_write_approvals?.forget} data-mcp-mark-read-url={shell.mcp_write_approvals?.mark_read}>
          <p id="write-approvals-status" role="status"></p></section>}
        <Part name="The starting questions">{modelAvailable === true ? <ChatStarters/> : <NoModelNotice available={modelAvailable} onOpenModels={onOpenModels}/>}</Part>
        <p id="chat-error" className="error" role="alert" hidden></p>
      </> : <p className="muted empty">Chat isn't set up for your company yet. Ask whoever runs Dezk for your company.</p>}
    </section>
    {/* A wide screen has no header pills; a limit warning and a connection notice sit above the composer. */}
    <Part name="The past conversations">{shell.chat && <PastConversations/>}</Part>
    {/* The owner (2026-11-16): on a wide screen the pills and the composer line share one line. */}
    <div className="composer-bar"><Part name="The status line">
      {!phone && <div className="chat-notices">{member && statusPills}<ConnectionNotice/></div>}
      {shell.chat && <ComposerLine/>}
    </Part></div>
    {shell.chat && <div id="chat-composer"></div>}
    {rails.map(item => <div key={item.id} id={`${item.id}-main`} className="room-main-column assistant-main" hidden></div>)}
    {shell.rooms && <div id="room-main" className="room-main-column" hidden></div>}
    <footer className="visually-hidden">Your computer is shared with your agents. Desktop access and agent work take turns.</footer>
  </main>;
});
