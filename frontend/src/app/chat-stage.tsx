/* Main chat column: header, agent float, conversation thread, starters, composer host, and assistant/room hosts. */
import type {ReactNode} from 'react';
import {AgentPill} from '../agent-pill';
import type {Bootstrap} from '../app-types';
import {GETTING_STARTED_GREETING, GETTING_STARTED_TOPICS, isGettingStarted} from '../bot-presets';
import {AgentApps} from '../bots';
import {ConversationArtifacts} from '../conversation-artifacts';
import {ConnectionNotice} from '../chat-notices';
import {NewChatButton} from '../composer';
import {ComposerLine} from '../composer-line';
import {ConversationTitle} from '../conversation-title';
import {NavIcon} from '../nav-icons';
import {PastConversations} from '../past-conversations';
import {RunStrip} from '../run-strip';
import {slotText} from '../slots';
import {useListedBots, type PanelState, type PanelViewKey, type ResolvedRail} from './shell';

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
  const guide = isGettingStarted(listed.bots.find(bot => bot.id === listed.current));
  return <section id="chat-starters" className={'chat-starters' + (guide ? ' chat-greeting' : '')} aria-labelledby="chat-starters-title">
    {guide && <p className="chat-greeting-text">{GETTING_STARTED_GREETING}</p>}
    <h3 id="chat-starters-title">{guide ? 'Topics' : 'Try a starting question'}</h3>
    <div>{(guide ? GETTING_STARTED_TOPICS : starters()).map(([label, prompt]) =>
      <button key={label} className="chip" type="button" data-prompt={prompt}>{label}</button>)}</div></section>;
}

export type ChatStageProps = {
  shell: Bootstrap['shell'];
  member: Bootstrap['member'];
  organization: string | undefined;
  phone: boolean;
  simple: boolean;
  simplePanel: PanelViewKey | null;
  panel: PanelState;
  roomOpen: boolean;
  assistantOpen: boolean;
  headerControls: boolean;
  filesAvailable: boolean;
  computerChip: ReactNode;
  statusPills: ReactNode;
  approvalRoutes: {list: string; decide: string; forget: string} | null | undefined;
  rails: ResolvedRail[];
  onShowPanel: () => void;
  onTogglePanel: () => void;
};

export function ChatStage({
  shell, member, organization, phone, simple, simplePanel, panel, roomOpen, assistantOpen,
  headerControls, filesAvailable, computerChip, statusPills, approvalRoutes, rails,
  onShowPanel, onTogglePanel,
}: ChatStageProps) {
  return <main id="overview" className="chat">
    <header className="chat-head"><button id="open-navigation" className="icon mobile-navigation-control" type="button" aria-label="Open navigation" aria-controls="mobile-navigation" aria-expanded="false" aria-haspopup="dialog"><span className="nav-glyph" aria-hidden="true">☰</span><span className="phone-back" aria-hidden="true">‹ Agents</span></button><div className="chat-title">
      {/* The owner (2026-11-02): no My Work › Agents breadcrumb; the rail already shows the list. The bot's name opens Edit bot. */}
      <span className="avatar small" id="chat-bot-avatar" aria-hidden="true">◇</span><button type="button" id="chat-bot-line" className="chat-bot-name" hidden
        title="Edit this agent" onClick={() => { if (!document.body.classList.contains('room-open')) window.dispatchEvent(new Event('platform:bot-edit')); }}></button>
      {/* ADR 0202 amendment of 2026-10-21: the conversation's title and its Rename control. */}
      {/* The owner (2026-11-03): on a wide screen the conversation title rides in the agent's float. */}
      {shell.chat && phone && <ConversationTitle/>}
      {/* Console v2: on a phone the run strip sits under the bot's name. */}
      <span className="chat-head-sub">{shell.chat && headerControls && <RunStrip/>}</span></div>
      <div className="chat-meta">{organization && <span className="pill" id="tenant-pill">{organization}</span>}
        <span id="chat-status" role="status">{shell.chat ? 'Connecting to your conversations…' : 'Chat unavailable'}</span>
        {/* Where the header is the control (a room, the split layout), it holds the computer chip too. */}
        {/* Owner, 2026-11-07: the shown agent's running apps, as a count that opens them. */}
        {!phone && headerControls && !roomOpen && <AgentApps/>}
        {!phone && headerControls && !roomOpen && <ConversationArtifacts/>}
        {!phone && headerControls && filesAvailable && computerChip}
        <a id="conversation-link" className="quiet-link" hidden>Saved link</a>
        {/* The owner (2026-11-02): on a wide screen the model and reach pills share the header's one line. */}
        {/* The owner (2026-11-02): a gear and a word open the agent's computer, routines, skills and settings. */}
        {shell.chat && headerControls && !roomOpen && !assistantOpen && <NewChatButton/>}
        <button id="show-panel" className="icon" type="button" title="Agent settings: computer, routines and skills" aria-label={phone && !simple ? "Agent menu: computer, routines, skills and settings" : simple ? "Show the agent's computer" : 'Agent settings'} onClick={onShowPanel}>
          <span className="panel-glyph" aria-hidden="true"><NavIcon name="settings"/>Agent settings</span><span className="phone-dots" aria-hidden="true">•••</span></button></div></header>
    {/* The owner (2026-11-02): the pill opens the panel, and a second click closes it. */}
    {/* The owner (2026-11-03): Full mode floats the agent too; the float holds the agent, the conversation
        title and Simple mode's computer icon, and the idle header hides. */}
    {shell.chat && !phone && <AgentPill open={simple ? !!simplePanel : panel !== 'panel-hidden'}
      onOpen={onTogglePanel}
      computer={filesAvailable && !headerControls ? computerChip : undefined}>
      <ConversationTitle/>
      {!headerControls && <RunStrip/>}
      {!headerControls && <AgentApps/>}
      {!headerControls && <ConversationArtifacts/>}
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
  </main>;
}
