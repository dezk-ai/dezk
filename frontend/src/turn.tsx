import {Fragment, memo, useEffect, useMemo, useRef, useState} from 'react';
import {ActionMenu, type ActionMenuItem} from './action-menu';
import {ControlIcon} from './control-icons';
import {useSimpleMode} from './interface-mode';
import {StarButton} from './library-store';
import {CopyButton} from './copy-button';
import {isSilentIgnoreReply, replyText, speak, stopReading, useReplyListen} from './read-aloud';
import {withoutSilentMarker} from './silent-run';
import {showToast} from './toast';
import {CitationWarnings, SourceRecord, sourceId, sourceLabel, sourceNames, webHost, type CitationDetails} from './citation-evidence';
import {openCitation, registerSources, type SourceDetail} from './source-card';
import {CONTINUE_TEXT, findPasteMarkers, messageText, pasteFilenameForMarker, plural} from './text';
import {AppApprovalCard} from './inbound-apps';
import {InstructionProposalCard, type ProposalActions} from './bot-proposals';
import {BackgroundQuestionCard, type AnswerQuestion, type BackgroundQuestion, type StopJob} from './background-question';
import {ClarificationCard, clarificationProse, hasClarificationCard, type ClarificationQuestion} from './clarification-card';
import {Remembered, type RememberedActions} from './remembered';
import {SkillDraftCard, type SkillDraftActions} from './skill-draft';
import {FileCard, sizeLabel, type ShownFile} from './file-preview';
import {PAGE} from './page-preview';
import {openBeside, usePaneNumber} from './pane-state';
import {artifactState, isArtifact, paneRoom} from './pane-spec';
import {durationLabel, tokenLabel, useLiveRunUsage} from './run-usage';
import {formatRoute, parseRoute} from './route';
import {ShareToRoom, type RoomRequest} from './room-share';
import {RoutineRoomCard} from './routines';
import {GoalCard} from './goals';
import type {Turn} from './history';
import {saidHead, saidLabel, saidTime, YOU} from './speaker';
import {answerWait, providerWait} from './time';
import {ToolChipRow, ToolResultList, pairToolSteps, type PairedToolStep} from './tool-result';
import {CheckIcon, SpinnerIcon} from './tool-result/icons';
import {Answer, withoutWrittenCall} from './turn-answer';
export {Answer, REVEAL_MS} from './turn-answer';
import {actionName, livePhase, notesSaves, planProgress, platformLoaded, type PlanItem, type ReadService, type StepRecord} from './turn-steps';
export {actionArgument, actionName, LIVE_NAMES, livePhase, liveStep, notesSaves, notesStep, planProgress, type PlanItem, type ReadService, type StepRecord} from './turn-steps';
// docs/editions.md (amendment of 2026-11-26): an extension adds the cards of a turn (`turn.card`), the status of a turn paused at
// its limit (`turn.notice`), and the names and the read notices of its connectors (`turn.source`, citation-evidence.tsx).
import {extensionText, registeredEntries, useSlot} from './slots';
import type {MouseEvent as ReactMouseEvent, ReactNode, RefObject} from 'react';

/** docs/editions.md (amendment of 2026-11-26): the props of a `turn.card` entry. The slot shows twice under the answer:
 * `request` cards answer requests of the turn's agent and come before the room routine cards; `record` cards show what
 * the agent did and come after them. An entry gives its cards for one place and nothing for the other places.
 * Note: `status` cards take the place of the status text of a turn paused at an extension's limit. */
export type TurnCardProps = {turn: ChatTurn; running: boolean; place: 'request' | 'record' | 'status'};

/** docs/editions.md (amendment of 2026-11-26): the data of a `turn.notice` entry. `codes` are the failure codes of the
 * extension's limits: a turn that failed with one of them is paused, as at its time or round limit, and its status is
 * the `status` cards of the `turn.card` slot. Without an entry no failure code is an extension's limit. */
export type PauseNotice = {codes: readonly string[]};
/* The cards of the offered `turn.card` entries for one place. A call, not a component, so that a turn without a card
 * renders nothing more. */
const turnCards = (props: TurnCardProps) => useSlot('turn.card').map(entry =>
  <Fragment key={'turn-card-' + entry.id}>{entry.elements?.(props)}{entry.render?.(props)}</Fragment>);
/* The failure codes of the registered extension limits, offered or not: a code grants nothing, and a turn at such a
 * limit is paused also where the page shows no entry of it. */
const extensionLimit = (turn: ChatTurn) => registeredEntries('turn.notice')
  .some(entry => (entry.data as PauseNotice | undefined)?.codes?.includes(turn.failure?.code || ''));

export type ChatTurn = Turn & {
  text: string; chunks: string[]; run?: string; request?: string; state?: string; outcome?: string; origin?: string;
  /** The name of the routine that woke this turn; untrusted text. */
  routine?: string;
  /** ADR 0313 amendment: this routine run completed and its answer says that it has nothing to report. */
  silent?: boolean;
  /** ADR 0290: this turn summarized the conversation's earlier messages. */
  compacted?: boolean;
  /** ADR 0317: the facts that this turn saved to the agent's memory from the member's messages. */
  remembered?: string[];
  /** The history this turn sent, in percent of its model's compaction threshold. */
  context_percent?: number;
  /* The tokens behind the percent; a turn finished before them has none. */
  context_tokens?: {window: number; threshold: number; used: number; caching_off?: true};
  /** ADR 0260: the agent whose text this turn delivers; the host's label, and the member's own text. */
  agent?: string;
  steering?: {sequence: number; text: string; spoken?: boolean}[];
  attachments?: {id?: string; name: string; size: number}[];
  shown?: ShownFile[];
  citation_details?: CitationDetails;
  verification?: {code: string; checks: string[]}; stopped?: 'time' | 'rounds' | 'repeats' | 'corrections';
  // ADR 0068 amendment 2026-10-14: leading chunks written before the host's correction round.
  set_aside?: number;
  // The set-aside chunks are an answer that a broken reply stream interrupted.
  answer_restarted?: boolean;
  /** Client-only optimistic placeholder turn before admission completes. */
  optimistic?: boolean;
  failure?: {message: string; code: string}; feedback?: {rating: string; comment: string};
  actions?: {type: string; round: number; name: string; origin: string; text: string; truncated?: boolean; omitted_after?: number; preload?: boolean; call_id?: string; routine?: string;
    // A view that an extension's `tools.action_views` part adds to its own steps; its card reads it.
    command?: unknown}[];
  actions_omitted?: number; sources?: string[]; citations?: string[];
  // The title and snippet of each web source, in the order of `sources`.
  source_details?: SourceDetail[];
  plugins?: {name: string; revision: number; reported?: string}[];
  connector_health?: {outcome: string; name?: string}[];
  // `waits_until`: a turn that waits for its model provider, or for the answer to `question`, waits until then, in seconds since 1970.
  waiting?: string; waits_until?: number; question?: BackgroundQuestion; sending?: boolean;
  // ADR 0316: a restart interrupted this turn and it continued from its recorded steps.
  resumed?: boolean;
  // ADR 0178: from the activity log, on a history page.
  started_at?: number | null; finished_at?: number | null;
  // ADR 0178: the steps the bot proposed after its answer, cut from the answer by the host.
  alignment?: {mode: string; decision: string; reason?: string; statement_version: number};
  clarification?: ClarificationQuestion[];
};
export type TurnActions = {
  openModelKeys?: () => void;
  retry: (text: string, attachments?: string[]) => Promise<boolean>;
  queue: (conversation: string, turn: ChatTurn) => Promise<void>;
  /** Withdraws a message that waits behind the turn that Stop ends. */
  cancel?: (conversation: string, turn: ChatTurn) => Promise<void>;
  // ADR 0133, 2026-10-10: share a finished answer to a room the member is in.
  room?: RoomRequest;
  answerQuestion?: AnswerQuestion;
  stopJob?: StopJob;
} & Partial<ProposalActions> & Partial<SkillDraftActions> & Partial<RememberedActions>;
// A turn the host finished as failed (a model service error, an answer
// that was not grounded) is a failure the member can retry, not "Incomplete".
export const failed = (turn: ChatTurn) => turn.outcome === 'incomplete' && ['retired', 'canceled'].includes(turn.state || '')
  || turn.outcome === 'canceled' && !!turn.failure || turn.outcome === 'failed';
// ADR 0131: a turn its time or round limit ended; Continue starts a new turn
// that picks up from the conversation, with its own limits.
// ADR 0131 amendment 2026-10-06: the turn says how to resume; Qwen restarted
// the skill on two of eight continued runs and paused again.
// A limit of an extension pauses a turn like its time or round limit (`turn.notice`).
const LIMIT_FAILURES = ['turn-time-limit', 'tool-round-limit', 'model-answer-empty'];
export const paused = (turn: ChatTurn) => !!turn.stopped || turn.outcome === 'round_limit'
  || (failed(turn) && (LIMIT_FAILURES.includes(turn.failure?.code || '') || extensionLimit(turn)));
/** Whether a turn is paused at a limit of an extension: its status is the extension's (a `status` card of `turn.card`). */
const pausedAtExtensionLimit = (turn: ChatTurn) => paused(turn) && extensionLimit(turn);
const uuid = (value: string) => /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(value);

/* A number that goes up when ``signal`` changes, at most once per sweep of the bar, so a fast stream of
 * answer text moves the bar steadily and a pause leaves it still. */
const PULSE_MS = 700;
function useProgressPulse(signal: string) {
  const [pulse, setPulse] = useState(0);
  const last = useRef(0), seen = useRef(signal);
  useEffect(() => {
    if (!signal || signal === seen.current) return;
    seen.current = signal;
    const wait = Math.max(0, last.current + PULSE_MS - Date.now());
    const timer = window.setTimeout(() => { last.current = Date.now(); setPulse(value => value + 1); }, wait);
    return () => clearTimeout(timer);
  }, [signal]);
  return pulse;
}
function ActionButton({children, action, offline, small = false}: {children: ReactNode; action: () => Promise<void>; offline: boolean; small?: boolean}) {
  const [busy, setBusy] = useState(false);
  const [unconfirmed, setUnconfirmed] = useState(false);
  const pending = useRef(false);
  return <button type="button" className={'secondary' + (small ? ' small-button' : '')} disabled={busy || offline || unconfirmed}
    title={unconfirmed ? 'Refresh the page to see whether this worked.' : undefined}
    onClick={async () => {
    if (pending.current || unconfirmed) return;
    pending.current = true; setBusy(true);
    try { await action(); } catch {
      setUnconfirmed(true);
      const msg = 'We couldn\u2019t confirm that. Refresh the page to see whether it worked before trying again.';
      showToast(msg, {tone: 'error', dedupeKey: 'turn-action'});
    }
    finally { pending.current = false; setBusy(false); }
  }}>{children}</button>;
}
/* A turn is retried or continued once: the button goes after its first use, so
 * repeated clicks cannot queue duplicate turns (GUI sweep). The set
 * outlives the row, which the history list may unmount while scrolling. */
const retried = new Set<string>();
function RetryButton({turn, offline, run, label, icon = false, children}: {turn: ChatTurn; offline: boolean; run: () => Promise<boolean>; label?: string; icon?: boolean; children?: ReactNode}) {
  const [used, setUsed] = useState(() => retried.has(turn.message));
  if (used) return <span className="muted small chat-retried">Sent again below</span>;
  // A send that fails brings the button back.
  return <button type="button" className={icon ? 'quiet chat-retry-icon' : 'secondary small-button'} disabled={offline}
    aria-label={icon ? label : undefined} title={icon ? label : undefined}
    onClick={async () => {
      if (retried.has(turn.message)) return;
      retried.add(turn.message); setUsed(true);
      let sent = false;
      try { sent = await run(); } catch { sent = false; }
      if (!sent) { retried.delete(turn.message); setUsed(false); }
    }}>{icon ? <ControlIcon name="reload"/> : children}</button>;
}
// A read names its service. A company MCP connector tool is `connector.<label>.<tool>`, so its service is
// the label. docs/editions.md: an extension names the service of its own tools (`turn.source`), and may give the
// account name and the notices of their failed reads.
export function readService(name = ''): ReadService {
  for (const named of sourceNames().readServices) {
    const found = named(name);
    if (found) return found;
  }
  const parts = name.startsWith('connector.') ? name.slice('connector.'.length).split('.') : [];
  return {service: parts[0] ?? ''};
}
const health = (outcome: string, provider: string, notices: Record<string, string> = {}): string => notices[outcome] ?? (({
  empty: 'The connector returned no matching items.',
  'credential-expired': `Your ${provider} connection has expired or was revoked.`,
  // A company rule that turns a read off and a provider refusal give the same outcome.
  'missing-permission': `Your company or the ${provider} connection did not allow this read. Ask your company administrator, or reconnect.`,
  throttled: `${provider} is limiting requests right now. Try again in a few minutes.`,
  'connector-failure': 'The connector could not complete this read. Try again later.',
} as Record<string, string>)[outcome] || '');
// An extension may name a read outcome of its own (docs/editions.md, `turn.source`).
const extensionHealth = (outcome: string): string | undefined => sourceNames().outcomeNotices[outcome];
// Outcomes the member fixes in Connections (a link, not "below").
const RECONNECT = ['credential-expired', 'missing-permission'];
export type HealthNotice = {key: string; outcome: string; count: number; text: string; reconnect: boolean};
// One notice per outcome, with how many reads it covers; Per service.
export function healthNotices(turn: ChatTurn, simple = false): HealthNotice[] {
  const notices: HealthNotice[] = [];
  for (const item of turn.connector_health || []) {
    if (simple && item.outcome === 'empty') continue;
    const {service, provider, notices: own} = readService(item.name);
    // A record from before an internal issue names no tool; without an extension's name it names the account.
    const detail = health(item.outcome, provider ?? (service || 'account'), own);
    // A record from before an internal change may name no tool; it keeps the general prefix.
    const text = extensionHealth(item.outcome) || (item.outcome === 'empty' || !service ? detail && 'Connected account: ' + detail
      : detail && `Could not read ${service} \u00b7 ${detail}`);
    if (!text) continue;
    const key = item.outcome + ':' + service;
    const seen = notices.find(notice => notice.key === key);
    if (seen) seen.count += 1; else notices.push({key, outcome: item.outcome, count: 1, text, reconnect: RECONNECT.includes(item.outcome)});
  }
  return notices;
}
const openConnections = () => { location.hash = formatRoute({...parseRoute(location.hash), drawer: 'connectors'}); };
// The reads of a completed turn that failed, so the turn does not read as a plain success.
export const failedReads = (turn: ChatTurn) => (turn.connector_health || [])
  .filter(item => item.outcome !== 'empty' && (health(item.outcome, '') || extensionHealth(item.outcome))).length;
const modelConfiguration = (turn: ChatTurn) => ['provider-authentication', 'model-not-served', 'model-credential-unavailable', 'model-connection-security'].includes(turn.failure?.code || '');
const contextLimited = (turn: ChatTurn) => ['model-context-limit', 'model-context-size-limit'].includes(turn.failure?.code || '');

export function turnStatus(turn: ChatTurn) {
  if (turn.outcome === 'completed' && turn.stopped)
    return turn.stopped === 'repeats'
      ? 'Paused · the agent kept repeating steps it had already done. Continue picks up where it stopped.'
      : turn.stopped === 'corrections'
      // The answer came from a final round the correction limit forced; it may be partial.
      ? 'Paused at the correction limit · the agent answered from the steps it had already taken. Check the answer; Continue picks up where it stopped.'
      : `Paused at the ${turn.stopped === 'time' ? 'time' : 'step'} limit · Continue picks up where it stopped.`;
  if (turn.outcome === 'completed' && failedReads(turn)) {
    const count = failedReads(turn);
    return `Completed with ${count === 1 ? 'a failed read' : count + ' failed reads'} · The agent could not read what it asked for, so the answer does not include it.`;
  }
  if (turn.outcome === 'completed') return 'Completed';
  if (turn.outcome === 'unverified') {
    const {checkLabels: labels, checkNotices} = sourceNames();
    // A check that the table does not name reads as the label of its first part and its kind, never as "x.kind".
    const label = (check: string) => labels[check] || (labels[check.split('.')[0]]
      ? labels[check.split('.')[0]] + ' ' + check.split('.').slice(1).join(' ') : check);
    const detail = turn.verification;
    if (detail?.code === 'unread-citations') return turn.citation_details
      ? 'Check this answer · Some citations could not be verified. See citation details.'
      : 'Check this answer · It cites items the agent did not read during this reply.';
    // docs/editions.md: an extension that checks its own reads gives the notice of each of its check codes.
    const notice = detail?.checks.length && Object.hasOwn(checkNotices, detail.code) ? checkNotices[detail.code] : null;
    if (notice) return notice(detail!.checks.map(label).join(', '));
    return 'Check this answer · The agent may not have read the sources it needed. Ask it to look again, or check the sources yourself.';
  }
  if (turn.outcome === 'round_limit') return 'Paused · the agent reached its step limit before answering. Continue picks up where it stopped.';
  if (paused(turn)) return (turn.failure?.code === 'turn-time-limit' ? 'Paused at the time limit' : 'Paused')
    + ' · no answer yet. Continue picks up where it stopped.';
  // The member's own Cancel is not a failure to retry (GUI sweep, 2026-10-11).
  if (turn.failure?.code === 'canceled-by-member' && turn.outcome !== 'completed') return 'Canceled · send it again to run it.';
  if (failed(turn) && modelConfiguration(turn)) return 'Not answered · check the model settings before retrying.';
  if (failed(turn) && contextLimited(turn)) return 'Not answered · address the context limit before retrying.';
  if (failed(turn)) return 'Not answered · send it again to retry.';
  if (turn.outcome === 'canceled' || turn.state === 'canceled') return 'Canceled · incomplete answer';
  if (turn.sending) return 'Sending…';
  // A wait reason that only an extension sets has its words in the text entry `turn.waiting.<reason>`.
  const extensionWait = turn.state === 'queued' && turn.waiting ? extensionText(`turn.waiting.${turn.waiting}`) : undefined;
  if (extensionWait) return extensionWait;
  if (turn.state === 'queued' && turn.waiting === 'provider' && turn.waits_until && turn.waits_until * 1000 > Date.now()) return providerWait(turn.waits_until) + '.';
  if (turn.state === 'queued' && turn.waiting === 'answer')
    return turn.waits_until && turn.waits_until * 1000 > Date.now() ? answerWait(turn.waits_until) + '.' : 'Waiting for your answer.';
  if (turn.state === 'queued' && turn.waiting === 'desktop')
    return 'Waiting · you have the agent\u2019s computer open. The agent starts when you release the computer or its session ends.';
  // ADR 0300: an agent runs one turn at a time; turns of other agents run beside it.
  if (turn.state === 'queued' && turn.waiting === 'agent')
    return 'Waiting · the agent is still working on an earlier message here. This one starts when that ends.';
  // Another agent's turn holds the computer.
  if (turn.state === 'queued' && turn.waiting === 'turn')
    return 'Waiting · another agent turn is running on this computer. This message starts when that turn ends.';
  if (turn.state === 'queued') return 'Waiting for the computer.';
  return ({admitted: 'Answering…', canceling: 'Canceling · the agent may finish its current step first.', unsubmitted: 'Saved but not sent yet · choose Send now to send it.'} as Record<string, string>)[turn.state || ''] || 'Incomplete';
}
/* ADR 0178: each state shows a shape, a colour and its words together. Colour is kept for the live
 * and abnormal states: running is cyan, failed red, paused or unchecked amber; the rest are neutral. */
export type TurnState = 'running' | 'failed' | 'paused' | 'check' | 'waiting' | 'canceled' | 'done';
export function turnState(turn: ChatTurn): TurnState {
  if (turn.outcome === 'completed' && !turn.stopped) return failedReads(turn) ? 'check' : 'done';
  if (turn.outcome === 'unverified') return 'check';
  if (paused(turn)) return 'paused';
  if (turn.failure?.code === 'canceled-by-member' && turn.outcome !== 'completed') return 'canceled';
  if (failed(turn)) return 'failed';
  if (turn.outcome === 'canceled' || turn.state === 'canceled') return 'canceled';
  if (['admitted', 'canceling'].includes(turn.state || '') && turn.outcome === 'incomplete') return 'running';
  return 'waiting';
}
type TurnAction = NonNullable<ChatTurn['actions']>[number];
// ADR 0138: each app.publish request this turn made, answered in the conversation.
/* Pages that this agent showed, by workspace path, so a later page.publish request in the
 * same conversation finds the card to confirm. Turns render oldest first, so a request sees them. */
const shownPages = new Map<string, {file: ShownFile; message: string}>();
function rememberPages(turn: ChatTurn, conversation: string) {
  if (!uuid(turn.message)) return;
  for (const file of turn.shown || []) {
    if (file.type === PAGE && file.path) shownPages.set(conversation + '\0' + file.path, {file, message: turn.message});
  }
}

/* The paths of the page.publish requests that this turn's agent made. */
function pagePublishRequests(actions: ChatTurn['actions']): string[] {
  const found: string[] = [];
  for (const action of actions || []) {
    if (action.name !== 'page.publish' || action.type === 'tool_call' || action.truncated) continue;
    try {
      const value = JSON.parse(action.text);
      if (value && value.state === 'awaiting_user' && typeof value.path === 'string' && !found.includes(value.path)) found.push(value.path);
    } catch { /* not a request answer */ }
  }
  return found;
}

/* The shown page with its Publish confirmation open; the member confirms or cancels it. */
function PagePublishRequestCard({conversation, path}: {conversation: string; path: string}) {
  const shown = shownPages.get(conversation + '\0' + path);
  if (!shown) return <p className="muted small chat-page-publish-missing">Your agent asked to share {path}, but that page is not shown in this conversation. Ask it to show the page first.</p>;
  const {file, message} = shown;
  return <section className="chat-page-publish" aria-label={`Share request for ${file.title || file.name}`}>
    <FileCard name={file.name} title={file.title} type={file.type} size={file.size} autoOpen publishRequested
      source={{conversation, message, file: file.id}}/>
  </section>;
}

const runRequests = new Set<string>();
function publishRequests(actions: ChatTurn['actions']): string[] {
  const found: string[] = [];
  for (const action of actions || []) {
    if ((action.name !== 'app.publish' && action.name !== 'app.run') || action.type === 'tool_call' || action.truncated) continue;
    try {
      const value = JSON.parse(action.text);
      if (value && (value.state === 'pending' || (action.name === 'app.run' && (value.state === 'ready' || value.state === 'running')))
        && uuid(value.id) && !found.includes(value.id)) { found.push(value.id); if (action.name === 'app.run') runRequests.add(value.id); }
    } catch { /* not a request answer */ }
  }
  return found;
}
// ADR 0052 amendment 2026-10-08: each instruction proposal this turn's bot made.
// ADR 0133, 2026-10-11: each routine this turn's bot set up to post to a room.
// ADR 0230 slice 8: cronjob_manage answers with job_id; earlier turns' schedule.propose with id.
function roomRoutines(actions: ChatTurn['actions']): string[] {
  const found: string[] = [];
  for (const action of actions || []) {
    if (!['schedule.propose', 'cronjob_manage'].includes(action.name) || action.type === 'tool_call') continue;
    // The step's text can be cut before its room; the host's routine id is not.
    if (action.routine && uuid(action.routine)) { if (!found.includes(action.routine)) found.push(action.routine); continue; }
    if (action.truncated) continue;
    try {
      const value = JSON.parse(action.text);
      const id = value && (value.job_id ?? value.id);
      if (value && value.room && uuid(id) && !found.includes(id)) found.push(id);
    } catch { /* not a proposal answer */ }
  }
  return found;
}
// ADR 0316 section 8: the goal this turn's agent proposed; a later proposal takes the place of an earlier one.
function proposedGoal(actions: ChatTurn['actions']): string | null {
  let found: string | null = null;
  for (const action of actions || []) {
    if (action.name !== 'goal' || action.type === 'tool_call' || action.truncated) continue;
    try {
      const value = JSON.parse(action.text);
      if (value && value.status === 'proposed' && uuid(value.goal)) found = value.goal;
    } catch { /* not a proposal answer */ }
  }
  return found;
}
// ADR 0202 /learn: each personal skill draft this turn's bot made.
function skillDrafts(actions: ChatTurn['actions']): string[] {
  const found: string[] = [];
  for (const action of actions || []) {
    if (action.name !== 'personal_skills.draft' || action.type === 'tool_call' || action.truncated) continue;
    try {
      const value = JSON.parse(action.text);
      if (value && value.state === 'pending' && uuid(value.id) && !found.includes(value.id)) found.push(value.id);
    } catch { /* not a draft answer */ }
  }
  return found;
}
function instructionProposals(actions: ChatTurn['actions']): string[] {
  const found: string[] = [];
  for (const action of actions || []) {
    if ((action.name !== 'bot.propose_instructions' && action.name !== 'bot.propose_create')
        || action.type === 'tool_call' || action.truncated) continue;
    try {
      const value = JSON.parse(action.text);
      if (value && value.state === 'pending' && uuid(value.id) && !found.includes(value.id)) found.push(value.id);
    } catch { /* not a proposal answer */ }
  }
  return found;
}
function trailMark(status: PairedToolStep['status']) {
  if (status === 'running') return <SpinnerIcon />;
  if (status === 'success') return <CheckIcon />;
  return <span aria-hidden="true">×</span>;
}

function visiblePlan(items: PlanItem[]): {shown: PlanItem[]; hiddenCompleted: number; hiddenPending: number} {
  if (items.length <= 5) return {shown: items, hiddenCompleted: 0, hiddenPending: 0};
  const completed: PlanItem[] = [], activeOrPending: PlanItem[] = [];
  for (const item of items) {
    if (item.status === 'completed') completed.push(item);
    else activeOrPending.push(item);
  }
  const upcoming = activeOrPending.slice(0, 4);
  const keepCompleted = completed.length > 0 && upcoming.length < 4 ? [completed[completed.length - 1]] : [];
  return {
    shown: [...keepCompleted, ...upcoming],
    hiddenCompleted: completed.length - keepCompleted.length,
    hiddenPending: activeOrPending.length - upcoming.length,
  };
}
const BackgroundInfo = memo(function BackgroundInfo({
  steps,
  sources,
  sourceCount,
  plugins,
  defaultOpen = false,
  focusOnMount = false,
  onClose,
}: {
  steps: PairedToolStep[];
  sources?: string[];
  sourceCount: string;
  plugins?: ChatTurn['plugins'];
  defaultOpen?: boolean;
  focusOnMount?: boolean;
  onClose?: () => void;
}) {
  const [opened, setOpened] = useState(defaultOpen);
  const summaryRef = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!focusOnMount) return;
    const frame = requestAnimationFrame(() => summaryRef.current?.focus());
    return () => cancelAnimationFrame(frame);
  }, [focusOnMount]);
  return (
    <details
      className="muted small chat-loaded-only"
      open={defaultOpen || undefined}
      onToggle={event => {
        if (event.currentTarget.open) setOpened(true);
        else onClose?.();
      }}
    >
      <summary ref={summaryRef}>Background information loaded</summary>
      {opened && (
        <>
          {steps.length > 0 && (
            <div className="toolchips-rows chat-loaded-rows" role="list" aria-label="Background information loaded">
              {steps.map(item => (
                <div key={item.key} role="listitem">
                  <ToolChipRow item={item} />
                </div>
              ))}
            </div>
          )}
          {!!sources?.length && (
            <div className="chat-sources">
              <p className="chat-activity-heading">{sourceCount}</p>
              {sources.map((source, index) => <p key={index} className="muted chat-source">{source} · read</p>)}
            </div>
          )}
          {!!plugins?.length && (
            <details className="muted chat-plugins">
              <summary>Company add-ons available to this reply: {plugins.map(plugin => plugin.name).join(', ')}</summary>
              {plugins.map(plugin => (
                <p key={plugin.name} className="muted small">
                  {plugin.name} · version {plugin.revision}{plugin.reported ? ` · ${PLUGIN_STATES[plugin.reported] || 'status unknown'}` : ''}
                </p>
              ))}
            </details>
          )}
        </>
      )}
    </details>
  );
});
export function StepTable({steps, current = -1, foot}: {steps: StepRecord[]; current?: number; foot?: ReactNode}) {
  return <ToolResultList steps={steps} active={current >= 0} foot={foot}/>;
}
export function running(turn: ChatTurn) {
  return ['queued', 'admitted'].includes(turn.state || '') && turn.outcome === 'incomplete';
}
// ADR 0145: an attached file's chip opens the same preview as a shown file.
function Attachments({items, message}: {message: string; items: {id?: string; name: string; size: number}[]}) {
  const [open, setOpen] = useState<string | null>(null);
  const selected = items.find(item => item.id && item.id === open);
  return <>
    <ul className="chat-attachments" aria-label="Attached files">
      {items.map(item => <li key={item.id || item.name} className="chip">{item.id
        ? <button type="button" className="chip-button" aria-expanded={open === item.id} onClick={() => setOpen(open === item.id ? null : item.id!)}>📎 {item.name}</button>
        : <>📎 {item.name}</>} <small className="muted">{sizeLabel(item.size)}</small></li>)}
    </ul>
    {selected && <AttachmentFileCard key={selected.id} item={selected} message={message}/>}
  </>;
}

function AttachmentFileCard({item, message}: {item: {id?: string; name: string; size: number}; message: string}) {
  const pane = usePaneNumber(undefined, message, item.id!);
  return <FileCard name={item.name} size={item.size} source={{attachment: item.id!}} autoOpen pane={pane}
    beside={uuid(message) && uuid(item.id || '') ? () => openBeside({kind: 'attachment', message, attachment: item.id!}) : undefined}/>;
}

// A plugin's load state and the guidance check's reasons, in plain words.
// Older replies keep the reasons they were stored with, so those read the same way.
const PLUGIN_STATES: Record<string, string> = {loaded: 'loaded', refused: 'did not load'};
const UNCONFIGURED = ['No company alignment checker is configured.',
  'No guidance checker is set up for your company. A security administrator can set one up or turn the check off.'];
const ALIGNMENT_REASONS: Record<string, string> = {
  'No company alignment checker is configured.': UNCONFIGURED[1],
  'The required checker was unavailable.': 'The guidance check was not available. Try again shortly.',
  'The advisory checker was unavailable.': 'The guidance check was not available. Try again shortly.',
  'The required checker returned an invalid result.': 'The guidance check gave an unusable result. Try again shortly.',
  'The advisory checker returned an invalid result.': 'The guidance check gave an unusable result. Try again shortly.'};

// What a running turn read, counted by service: "3 wiki items". A source
// without a "service:kind/…" form (an older or test label) is shown as it is. An extension names its services (`turn.source`).
export function readSummary(sources: string[]) {
  const READ_NAMES = sourceNames().readNames;
  const counts = new Map<string, number>(), plain: string[] = [];
  for (const source of sources) {
    const service = /^([a-z][a-z0-9-]*):/.exec(source)?.[1];
    if (service) counts.set(service, (counts.get(service) || 0) + 1);
    else if (!plain.includes(source)) plain.push(source);
  }
  return [...[...counts].map(([service, count]) => {
    const [one, many] = READ_NAMES[service] || [`${service} item`, `${service} items`];
    return `${count} ${count === 1 ? one : many}`;
  }), ...plain].join(' · ');
}

/* Console v2: the sources a finished turn read, as links on its turn line. A link opens
 * the recorded source in the sources list under the answer, not the current item. */
const READ_LINKS = 3;
function ReadLinks({sources, message}: {sources: string[]; message: string}) {
  const open = (event: ReactMouseEvent, index: number) => {
    event.preventDefault(); event.stopPropagation();
    // The source card at the link; the sources list below is the fallback.
    if (openCitation(event.currentTarget as HTMLElement, sourceId(message, index))) return;
    const record = document.getElementById(sourceId(message, index)) as HTMLDetailsElement | null;
    if (!record) return;
    const list = record.closest('details.chat-sources') as HTMLDetailsElement | null;
    if (list) list.open = true;
    record.open = true;
    record.scrollIntoView({block: 'nearest'});
    record.querySelector('summary')?.focus();
  };
  return <span className="chat-turn-read"><span className="muted">read</span>{' '}
    {sources.slice(0, READ_LINKS).map((source, i) => <Fragment key={i}>{i ? ', ' : ''}<a href={'#' + sourceId(message, i)} onClick={event => open(event, i)}>{sourceLabel(source, i)}</a></Fragment>)}
    {sources.length > READ_LINKS ? ` and ${sources.length - READ_LINKS} more` : ''}</span>;
}

/* ADR 0280: the page's load time, the loaded versions of each shown path, and the paths whose pane opened by itself. */
const PAGE_LOADED = Date.now() / 1000;
const artifactVersions = new Map<string, Map<string, number>>();
const artifactOpened = new Set<string>();

/* A file the bot showed, with Open beside, or the number of the file pane that has it.
 * ADR 0280: an artifact is a compact card with its version; a live first version opens its pane. */
function ShownFileCard({file, conversation, message, slides}: {file: ShownFile; conversation: string; message: string; slides?: string}) {
  const pane = usePaneNumber(file.path, message, file.id);
  const key = conversation + '\0' + (file.path || '');
  if (file.path && file.created !== undefined) {
    const versions = artifactVersions.get(key) ?? new Map<string, number>();
    artifactVersions.set(key, versions.set(file.id, file.created));
  }
  const state = artifactState(file, [...(artifactVersions.get(key)?.values() ?? [])], PAGE_LOADED, window.innerWidth);
  useEffect(() => {
    if (!state.open || !file.path || artifactOpened.has(key)) return;
    artifactOpened.add(key);
    openBeside({kind: 'file', path: file.path});
  }, [state.open, key]);
  return <FileCard name={file.name} title={file.title} type={file.type} size={file.size} pane={pane}
    artifact={isArtifact(file.type)}
    compact={!!file.path && isArtifact(file.type) && paneRoom(window.innerWidth) > 0} shareable={isArtifact(file.type)}
    follow={file.path ? {conversation, path: file.path} : undefined} version={state.version > 1 ? `v${state.version} · updated` : ''}
    source={{conversation, message, file: file.id}} slides={slides ? {conversation, message, file: slides} : undefined}
    beside={() => openBeside(file.path ? {kind: 'file', path: file.path} : {kind: 'version', message, file: file.id})}/>;
}

const TurnListenStop = memo(function TurnListenStop({spoken, message, footerRef}: {spoken: string; message: string; footerRef: RefObject<HTMLDivElement | null>}) {
  const listenState = useReplyListen(spoken, message);
  if (!listenState || (!listenState.mine && !listenState.isLoading)) return null;
  return (
    <button type="button" className={'quiet small-button chat-listen' + (listenState.isLoading ? ' is-loading' : '')}
      aria-pressed={listenState.mine} aria-busy={listenState.isLoading || undefined}
      onClick={() => {
        stopReading(true);
        const footer = footerRef.current;
        requestAnimationFrame(() => {
          footer?.querySelector<HTMLButtonElement>('.chat-copy, .chat-more')?.focus();
        });
      }}>
      {listenState.isLoading && <span className="chat-listen-spin" aria-hidden="true"/>}
      {listenState.isLoading ? 'Loading…' : 'Stop reading'}
    </button>
  );
});

const TurnMoreMenu = memo(function TurnMoreMenu({
  spoken,
  message,
  conversation,
  items,
}: {
  spoken: string;
  message: string;
  conversation: string;
  items: ActionMenuItem[];
}) {
  const listenState = useReplyListen(spoken, message);
  const allItems = useMemo(() => {
    if (!listenState) return items;
    const online = listenState.online && !listenState.mine;
    const listenItem: ActionMenuItem = {
      key: 'listen',
      label: listenState.isLoading ? 'Loading…' : listenState.mine ? 'Stop reading' : 'Listen',
      hint: online ? 'online voice' : undefined,
      ariaLabel: online ? 'Listen with an online voice' : undefined,
      title: online ? 'Your browser sends the reply text to the company that makes the browser. Account › Read aloud offers other voices.' : undefined,
      icon: listenState.isLoading ? 'spinner' : listenState.mine ? 'stop' : 'listen',
      busy: listenState.isLoading,
      onClick: () => listenState.mine ? stopReading(true) : speak(spoken, message, conversation),
    };
    return [listenItem, ...items];
  }, [listenState, spoken, message, conversation, items]);
  if (!allItems.length) return null;
  return <ActionMenu ariaLabel="More actions for this answer" items={allItems} triggerClassName="quiet small-button chat-more" menuClassName="file-card-menu action-menu"/>;
});

export const TurnView = memo(function TurnView({turn, conversation, actions, offline = false, approvals, botName, botId, waitsBehind = false, isLast = false}: {turn: ChatTurn; conversation: string; actions: TurnActions; offline?: boolean; approvals?: {done: ReactNode; waiting: ReactNode}; botName?: string | null; botId?: string | null; waitsBehind?: boolean; isLast?: boolean}) {
  const simple = useSimpleMode();
  const a = turn.alignment;
  const showAlignment = a && !(a.mode === 'advisory' && a.decision === 'unavailable' && UNCONFIGURED.includes(a.reason || ''));
  const labels: Record<string, string> = {pass: 'no concerns', concern: 'a concern was noted', unavailable: 'the check was not available', block: 'blocked', hold: 'held for review'};
  const active = ['admitted', 'canceling'].includes(turn.state || '') && turn.outcome === 'incomplete';
  // The citation links of this answer open its source card.
  useEffect(() => turn.sources?.length ? registerSources(turn.message, turn.sources, turn.citations || [], turn.source_details) : undefined,
    [turn.message, turn.sources, turn.citations, turn.source_details]);
  rememberPages(turn, conversation);
  // The host found the reply was written without the connector read it needed.
  const ungrounded = turn.failure?.code === 'answer-not-grounded';
  // A read that failed names its service; that replaces the "not based on your data" banner.
  const banner = ungrounded && !!turn.chunks.length && !failedReads(turn);
  // The code is for support, never the explanation; it sits in the one Details of the turn.
  const supportCode = turn.failure && turn.outcome !== 'completed' && !extensionLimit(turn)
    && !['canceled-by-member', 'stopped-by-administrator'].includes(turn.failure.code) ? turn.failure.code : '';
  // Text the bot wrote before the host asked it to use its tools is kept apart.
  const setAside = !active && turn.set_aside && turn.set_aside < turn.chunks.length ? turn.set_aside : 0;
  const rawAnswer = turn.chunks.slice(setAside).join('');
  const showClarificationCard = isLast && !active && turn.outcome === 'completed' && hasClarificationCard(turn.clarification);
  const answerText = showClarificationCard ? clarificationProse(rawAnswer, turn.clarification!) : rawAnswer;
  const ignoredChatter = isSilentIgnoreReply(rawAnswer);
  // ADR 0313 amendment: the host marks a run that had nothing to report. Until then its marker can stream in, also
  // after working text, and a run that failed for its silence keeps it, so neither shows it.
  const silentRun = !!turn.silent;
  const shownAnswer = withoutSilentMarker(turn, answerText);
  // ADR 0305: the reply's text for Listen; the chat view follows completions for Auto-read (followTurns).
  const spoken = uuid(turn.message) && !ignoredChatter && !silentRun ? replyText(turn) : '';
  // Copy gives a finished answer as the member sees it, in Markdown.
  const copied = spoken ? withoutWrittenCall(shownAnswer, turn.text).trim() : '';
  const {botSteps, platformSteps, calls} = useMemo(() => {
    type ActionItem = NonNullable<ChatTurn['actions']>[number];
    const actionsList = turn.actions;
    if (!actionsList?.length) return {botSteps: [] as ActionItem[], platformSteps: [] as ActionItem[], calls: 0};
    const fromPlatform = platformLoaded(actionsList);
    const botList: ActionItem[] = [], platformList: ActionItem[] = [];
    let toolCalls = 0;
    actionsList.forEach(action => {
      if (fromPlatform(action)) { platformList.push(action); return; }
      botList.push(action);
      if (active && action.type === 'tool_call') toolCalls += 1;
    });
    return {botSteps: botList, platformSteps: platformList, calls: toolCalls};
  }, [turn.actions, active]);
  const publishedIds = useMemo(() => publishRequests(turn.actions), [turn.actions]);
  const publishedPages = useMemo(() => pagePublishRequests(turn.actions), [turn.actions]);
  const createdRoutines = useMemo(() => roomRoutines(turn.actions), [turn.actions]);
  const goal = useMemo(() => proposedGoal(turn.actions), [turn.actions]);
  const proposalsList = useMemo(() => instructionProposals(turn.actions), [turn.actions]);
  const draftsList = useMemo(() => skillDrafts(turn.actions), [turn.actions]);
  const [openToolCalls, setOpenToolCalls] = useState(0);
  const [shareOpen, setShareOpen] = useState(false);
  const [shareStatus, setShareStatus] = useState('');
  const [backgroundOpen, setBackgroundOpen] = useState(false);
  const [draftOpen, setDraftOpen] = useState(false);
  const footerRef = useRef<HTMLDivElement>(null);
  const draftSummaryRef = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!draftOpen) return;
    const frame = requestAnimationFrame(() => draftSummaryRef.current?.focus());
    return () => cancelAnimationFrame(frame);
  }, [draftOpen]);
  const plan = useMemo(() => active && turn.actions ? planProgress(turn.actions) : null, [active, turn.actions]);
  const phaseLabel = useMemo(() => active ? livePhase(turn.actions, turn.chunks, turn.state, plan) : '', [active, turn.actions, turn.chunks, turn.state, plan]);
  const pairedBotSteps = useMemo(() => active && botSteps.length ? pairToolSteps(botSteps, active, turn.outcome) : [], [active, botSteps, turn.outcome]);
  const {trailItems, earlierSteps} = useMemo(() => {
    if (!active || !pairedBotSteps.length) return {trailItems: [] as PairedToolStep[], earlierSteps: 0};
    const filtered = plan ? pairedBotSteps.filter(item => item.name !== 'todo_list') : pairedBotSteps;
    const omittedFromMiddle = Math.ceil((turn.actions_omitted || (turn.actions || []).reduce((sum, item) => sum + (item.omitted_after || 0), 0)) / 2);
    return {
      trailItems: filtered.slice(-3),
      earlierSteps: Math.max(0, filtered.length - 3) + omittedFromMiddle,
    };
  }, [active, pairedBotSteps, plan, turn.actions, turn.actions_omitted]);
  const planDisplay = useMemo(() => plan ? visiblePlan(plan.items) : null, [plan]);
  // Steps held back from the page are still steps, so the count includes them.
  const hidden = turn.actions_omitted || 0;
  // The owner (2026-11-17): while it runs, the tokens the agent writes in this turn, never the earlier turns that
  // each call sends again as context; and the bar moves when a step, answer text or tokens arrive, not on a timer.
  const written = useLiveRunUsage(turn.run, active, turn.actions?.length || 0)?.output_tokens || 0;
  const pulse = useProgressPulse(active ? `${turn.actions?.length || 0}:${turn.chunks.reduce((sum, chunk) => sum + chunk.length, 0)}:${written}` : '');
  const took = turn.started_at && turn.finished_at ? durationLabel(turn.finished_at - turn.started_at) : '';
  const read = uuid(turn.message) && turn.sources?.length ? <ReadLinks sources={turn.sources} message={turn.message}/> : null;
  const asked = saidTime(turn.started_at), answered = saidTime(turn.finished_at);
  /* A turn that set up a routine posting to a room has its own card; Share there read as part of it. */
  const canShare = ['completed', 'unverified'].includes(turn.outcome || '') && uuid(turn.message) && !!actions.room && turn.chunks.length > 0
    && !createdRoutines.length && !ignoredChatter && !silentRun;
  // Web search results are not read from an account; name where the sources came from.
  const webCount = (turn.sources || []).filter(source => webHost(source)).length;
  const sourceOrigin = !webCount ? 'from your connected accounts' : webCount === turn.sources?.length ? 'from the web'
    : 'from the web and your connected accounts';
  const sourceCount = turn.sources?.length ? `${plural(turn.sources.length, 'source')} read ${sourceOrigin}${turn.citations?.length ? `, ${plural(turn.citations.length, 'verified citation')} in the answer` : active ? ', citations pending' : ', none cited in the answer'}` : '';
  const sourceBadge = turn.sources?.length
    ? `${plural(turn.sources.length, 'source')}${turn.citations?.length ? ` · ${plural(turn.citations.length, 'verified citation')}` : ''}`
    : '';
  const hasToolChips = botSteps.length > 0 || hidden > 0;
  const canceled = turn.outcome !== 'completed' && (
    ['canceled-by-member', 'stopped-by-administrator'].includes(turn.failure?.code || '')
    || ((turn.outcome === 'canceled' || turn.state === 'canceled') && !turn.failure)
  );
  const showFooterMetadata = !canceled;
  // Console v2: what it read, counted by service inside the running box's collapsed activity drawer.
  const live = running(turn) && !!turn.sources?.length
    ? <p className="muted chat-live-read">Read · {readSummary(turn.sources)}</p>
    : null;
  const checks = <>
    {turn.resumed && <p className="muted chat-resumed">Resumed after a restart</p>}
    {!turn.sources?.length && !!turn.citations?.length && <p className="muted chat-sources">The answer cites sources the agent did not read in this reply.</p>}
    {healthNotices(turn, simple).map(notice => <p key={notice.key} className="muted chat-connector-health">{notice.text}{notice.count > 1 ? ` · ${notice.count} reads` : ''}
      {notice.reconnect && <> <button type="button" className="secondary small-button chat-reconnect" onClick={openConnections}>Reconnect in Connections</button></>}</p>)}
    {showAlignment && (!simple || a.decision !== 'pass') && <p className="muted chat-alignment">Checked against your company’s guidance: {labels[a.decision] || 'result unknown'}.{a.decision !== 'pass' && a.reason ? ' ' + (ALIGNMENT_REASONS[a.reason] || a.reason) : ''}</p>}
  </>;
  const pairedPlatformSteps = useMemo(
    () => platformSteps.length > 0 ? pairToolSteps(platformSteps, active, turn.outcome) : [],
    [platformSteps, active, turn.outcome],
  );
  const activeSources = active && turn.sources?.length ? turn.sources : undefined;
  const hasBackgroundInfo = pairedPlatformSteps.length > 0 || !!activeSources?.length || !!turn.plugins?.length;
  const backgroundInfo = useMemo(
    () => hasBackgroundInfo
      ? <BackgroundInfo steps={pairedPlatformSteps} sources={activeSources} sourceCount={sourceCount} plugins={turn.plugins} />
      : undefined,
    [hasBackgroundInfo, pairedPlatformSteps, activeSources, sourceCount, turn.plugins],
  );
  const moreItems: ActionMenuItem[] = [];
  if (!active) {
    if (canShare) {
      moreItems.push({
        key: 'share',
        label: 'Share to a room',
        icon: 'share',
        disabled: offline,
        onClick: () => { setShareStatus(''); setShareOpen(true); },
      });
    }
    if (showFooterMetadata && hasBackgroundInfo) {
      moreItems.push({
        key: 'background',
        label: backgroundOpen ? 'Hide background information' : 'Background information',
        icon: 'info',
        onClick: () => setBackgroundOpen(open => !open),
      });
    }
    if (setAside > 0) {
      const draftLabel = turn.answer_restarted ? 'Interrupted draft' : 'Earlier draft';
      moreItems.push({
        key: 'draft',
        label: draftOpen ? `Hide ${draftLabel.toLowerCase()}` : draftLabel,
        icon: 'preview',
        onClick: () => setDraftOpen(open => !open),
      });
    }
  }
  const visibleAttachments = useMemo(() => {
    if (!turn.attachments?.length) return [];
    if (!turn.text) return turn.attachments;
    const markers = findPasteMarkers(turn.text);
    if (!markers.length) return turn.attachments;
    const hidden = new Set(markers.map(m => pasteFilenameForMarker(m.marker)).filter((name): name is string => name !== null));
    return turn.attachments.filter(item => !hidden.has(item.name));
  }, [turn.attachments, turn.text]);
  const steeringNotes = turn.steering && turn.steering.length > 0 && (
    <div className="chat-turn-steering" role="note" aria-label="Follow-up messages">
      {turn.steering.map(item => <p key={item.sequence} className="chat-turn-steering-item">
        {messageText(item.text)}
      </p>)}
    </div>
  );
  // Console v2: the conversation reads as a log. The owner (2026-10-23): a line above each part names
  // who wrote it and the time, in the member's reported zone (ADR 0178 test 28); the member's part is tinted.
  const who = botName || 'Agent';
  // ADR 0260 section 3: another agent wrote this text, so it never reads as the member's.
  const delivered = turn.origin === 'agent-message' ? 'Message from' : turn.origin === 'agent-reply' ? 'Reply from' : null;
  // ADR 0316 section 4: the host wrote a background job's report; it is not the member's either.
  const report = turn.origin === 'job-report';
  const asker = delivered ? turn.agent || 'another agent' : report ? 'Background job' : YOU;
  return <article className="chat-turn" data-run={turn.run || ''} data-message={uuid(turn.message) ? turn.message : undefined}>
    <div className={'log-row you said said-person' + (delivered || report ? ' from-agent' : '')} role="article" aria-label={saidLabel(asker, turn.started_at)}>
    {/* The owner (2026-11-17): no time on the prompt line; the answer's arrow shows it. */}
    {saidHead(asker, null, 'log-who')}<div className="log-body said-body">
    <p className="chat-user">{turn.origin === 'schedule' && <span className="chat-origin muted">From a routine · {turn.routine ? <><span className="chat-origin-name">{turn.routine}</span> · </> : null}</span>}{delivered && <span className="chat-origin muted">{delivered} <span className="chat-origin-name">{asker}</span> · </span>}{report && <span className="chat-origin muted">Background job report · </span>}{messageText(turn.text)}</p>
    {!active && steeringNotes}
    {visibleAttachments.length > 0 && <Attachments items={visibleAttachments} message={turn.message}/>}
    </div></div>
    {/* Owner 2026-11-18: no cursor blinks in the answer; the moving bar shows the agent is working. */}
    <div className={'log-row bot said said-reply' + (active ? ' running' : '') + (['queued', 'admitted'].includes(turn.state || '') && turn.outcome === 'incomplete' ? ' answering' : '')}
      role="article" aria-label={saidLabel(who, turn.finished_at)}>
    {/* The owner (2026-11-16): in a chat with one agent, its name above each answer was noise. The answer starts
      * under the prompt; the article's name still says who answered and when, and the time ends the answer. */}
    <div className="log-body said-body">
    {/* ADR 0290 section 6: the earlier messages the agent now sees as a summary. */}
    {turn.compacted && <p className="muted chat-compacted" role="note">Earlier messages were summarized to keep this conversation going.</p>}
    {/* Owner, 2026-11-19: the reply stream broke and the agent started the answer again. */}
    {setAside > 0 && turn.answer_restarted && <p className="muted chat-answer-restarted" role="note">The connection to the model dropped, so the agent started this answer again.</p>}
    {banner && <p className="chat-ungrounded" role="note">Not based on your connected data · The agent answered without reading the source this request needed. Nothing below was checked against your data.</p>}
    {hasToolChips && <ToolResultList steps={botSteps} active={active} outcome={turn.outcome} omitted={hidden} openSignal={openToolCalls}
      foot={uuid(turn.message) ? <button type="button" className="quiet small-button chat-action-beside" onClick={() => openBeside({kind: 'steps', message: turn.message})}>Open tool calls beside</button> : undefined}/>}
    {silentRun ? <p className="muted chat-silent-run" role="note">Nothing to report.</p>
      : ignoredChatter
      ? (!active && <p className="muted chat-ignored-chatter" role="note">Ignored background speech.</p>)
      : (!showClarificationCard || answerText) && <Answer text={shownAnswer} asked={turn.text} unverified={turn.outcome === 'unverified' || ungrounded}
          evidence={turn.citation_details} sources={turn.sources} message={turn.message} offset={turn.chunks.slice(0, setAside).join('').length}
          live={['queued', 'admitted'].includes(turn.state || '') && turn.outcome === 'incomplete'}/>}
    {showClarificationCard && <ClarificationCard key={turn.message} questions={turn.clarification!} disabled={offline} onSend={reply => actions.retry(reply)}/>}
    {turn.state === 'queued' && turn.question && actions.answerQuestion && <BackgroundQuestionCard conversation={conversation} question={turn.question} disabled={offline} answer={actions.answerQuestion}
      stop={uuid(turn.run || '') && actions.cancel ? {
        label: 'Stop run',
        ariaLabel: 'Stop waiting routine run',
        groupLabel: 'Confirm run stop',
        question: 'Stop this waiting run? Steps it already took are not undone.',
        confirm: 'Stop run',
        cancel: 'Keep waiting',
        onStop: () => actions.cancel!(conversation, turn),
      } : undefined}/>}
    <CitationWarnings details={turn.citation_details}/>
    {/* A save to the notes is visible under the answer, not only among the steps. */}
    {!active && notesSaves(turn).map(line => <p key={line} className="muted chat-notes-saved"><span aria-hidden="true">✎ </span>{line}. Type /memory to see {line.endsWith('profile') ? 'it' : 'them'}.</p>)}
    {!active && actions.undoRemembered && <Remembered facts={turn.remembered} disabled={offline}
      undo={() => actions.undoRemembered!(conversation, turn.message)}/>}
    {/* The banner or the failed-read notice already says it; the sentence is not repeated. */}
    {turn.failure && turn.outcome !== 'completed' && !extensionLimit(turn) && !(ungrounded && (banner || failedReads(turn)))
      && <p className="muted chat-turn-failure">{turn.failure.message}</p>}
    {/* A deck's rendered slides open in its pane, not as a card of their own. */}
    {uuid(turn.message) && turn.shown?.filter(file => !file.of).map(file => <ShownFileCard key={file.id} file={file} conversation={conversation} message={turn.message}
      slides={turn.shown?.find(item => item.of === file.id)?.id}/>)}
    {publishedIds.map(id => <AppApprovalCard key={id} request={id} run={runRequests.has(id)}/>)}
    {publishedPages.map(path => <PagePublishRequestCard key={path} conversation={conversation} path={path}/>)}
    {turnCards({turn, running: running(turn), place: 'request'})}
    {actions.room && createdRoutines.map(id => <RoutineRoomCard key={id} conversation={conversation} schedule={id} request={actions.room!}/>)}
    {actions.room && goal && <GoalCard key={goal} conversation={conversation} id={goal} request={actions.room}/>}
    {turnCards({turn, running: running(turn), place: 'record'})}
    {actions.proposal && actions.decideProposal && proposalsList.map(id =>
      <InstructionProposalCard key={id} id={id} actions={actions as ProposalActions}/>)}
    {actions.skillDraft && actions.closeSkillDraft && draftsList.map(id =>
      <SkillDraftCard key={id} id={id} conversation={conversation} actions={actions as SkillDraftActions}/>)}
    {/* The owner (2026-10-21): the steps start collapsed, also on a failed run or one with an
      * approval; the failure text and a waiting approval card stay outside them, and decided
      * approval cards are inside them (owner, 2026-11-25). Simple mode hides the support code. */}
    {/* The owner (2026-11-16, 2026-11-17): keep the line under an answer quiet — no rating or
      * no-tools noise; Retry, Continue, sources and a warning status stay. */}
    {/* The owner (2026-12-28): Listen, Share to a room, beside views, Background information, and
      * Earlier/Interrupted draft moved into the ⋯ menu, while icon-only Copy and active Stop reading
      * stay inline. */}
    {!active && <div className="chat-turn-footer" ref={footerRef}>
      <p className={'muted chat-turn-status' + (turn.outcome === 'unverified' || turnState(turn) === 'check' ? ' warning' : '') + (turnStatus(turn) === 'Completed' ? ' plain' : '')} data-state={turnState(turn)}><span className={'state-mark ' + turnState(turn)} aria-hidden="true"></span>{pausedAtExtensionLimit(turn) ? turnCards({turn, running: running(turn), place: 'status'}) : turnStatus(turn)}</p>
      {failed(turn) && ['provider-authentication', 'model-credential-unavailable'].includes(turn.failure?.code || '') && actions.openModelKeys
        && <button type="button" className="secondary small-button" onClick={actions.openModelKeys}>Check model keys</button>}
      {waitsBehind && !turn.sending && uuid(turn.run || '') && actions.cancel
        && <ActionButton small offline={offline} action={() => actions.cancel!(conversation, turn)}>Cancel message</ActionButton>}
      {paused(turn) ? <RetryButton turn={turn} offline={offline} run={() => actions.retry(CONTINUE_TEXT)}>Continue</RetryButton>
        : failed(turn) && turn.text && <RetryButton turn={turn} offline={offline} icon label={contextLimited(turn) || modelConfiguration(turn) ? 'Retry after changes' : 'Retry'} run={() => actions.retry(turn.text, (turn.attachments || []).flatMap(item => item.id || []))}/>}
      <TurnListenStop spoken={spoken} message={turn.message} footerRef={footerRef}/>
      {showFooterMetadata && !!turn.sources?.length && <details className="chat-sources">
        <summary>{sourceBadge}</summary>
        <div className="chat-sources-head">
          <p className="muted small chat-sources-detail">{sourceCount}</p>
          <button type="button" className="quiet small-button chat-sources-beside"
            onClick={() => openBeside({kind: 'sources', message: turn.message})}>Show sources<span className="source-beside-label"> beside</span></button>
        </div>
        {read && <p className="muted chat-no-actions">{read}</p>}
        {turn.sources.map((source, index) => <SourceRecord key={index} source={source} index={index} message={turn.message} cited={!!turn.citations?.includes(source)}/>)}
      </details>}
      {copied && <CopyButton text={copied} className="quiet small-button chat-copy" iconOnly ariaLabel="Copy answer"/>}
      {uuid(turn.message) && uuid(conversation) && <StarButton kind="message"
        title={(turn.text || copied || 'Saved message').trim().replace(/\s+/g, ' ').slice(0, 120)}
        metadata={{
          conversation,
          message: turn.message,
          ...(botId && uuid(botId) ? {bot: botId} : {}),
          ...(botName ? {bot_name: botName.slice(0, 80)} : {}),
          ...(copied ? {snippet: copied.replace(/\s+/g, ' ').slice(0, 200)} : {}),
          ...(typeof turn.cursor === 'number' && turn.cursor >= 0 ? {turn: turn.cursor} : {}),
        }}/>}
      <TurnMoreMenu spoken={spoken} message={turn.message} conversation={conversation} items={moreItems}/>
      {shareStatus && <span className="muted small chat-share-status" role="status">{shareStatus}</span>}
      {!simple && (asked || took) && (
        <span className="chat-turn-meta muted num">
          {asked && <><time dateTime={asked.iso}>{asked.text}</time>{answered && <> – <time dateTime={answered.iso}>{answered.text}</time></>}</>}
          {took && <>{asked ? ' · ' : ''}{took}</>}
        </span>
      )}
    </div>}
    {!active && shareOpen && canShare && actions.room && <ShareToRoom conversation={conversation} message={turn.message} request={actions.room} offline={offline}
      onClose={() => setShareOpen(false)}
      onShared={roomName => { setShareOpen(false); setShareStatus(`Shared to ${roomName}.`); }}/>}
    {!active && showFooterMetadata && backgroundOpen && hasBackgroundInfo && (
      <BackgroundInfo steps={pairedPlatformSteps} sources={activeSources} sourceCount={sourceCount} plugins={turn.plugins} defaultOpen focusOnMount onClose={() => setBackgroundOpen(false)} />
    )}
    {!active && !simple && supportCode && <p className="muted small chat-failure-code full-only">Code for support: <code>{supportCode}</code></p>}
    {!active && approvals?.done}
    {!active && setAside > 0 && draftOpen && <details className="chat-set-aside-details" open
      onToggle={event => { if (!event.currentTarget.open) setDraftOpen(false); }}>
      <summary ref={draftSummaryRef} className="muted small">{turn.answer_restarted ? 'Interrupted draft' : 'Earlier draft'}</summary>
      <section className="chat-set-aside" aria-label={turn.answer_restarted ? 'Interrupted draft' : 'Earlier draft'}>
        <p className="muted small chat-set-aside-label">{turn.answer_restarted
          ? 'Interrupted draft, before the connection to the model dropped · not checked against your data'
          : 'Earlier draft, before the agent used its tools · not checked against your data'}</p>
        <Answer text={turn.chunks.slice(0, setAside).join('')} asked={turn.text} unverified evidence={turn.citation_details} sources={turn.sources} message={turn.message}/>
      </section>
    </details>}
    {simple && checks}
    {active && steeringNotes}
    {/* The owner (2026-11-17): less clutter, more movement. A running turn is one arrow and a moving bar; the
      * arrow opens the live steps. No box, no Working text, no clock; Stop is only in the composer. */}
    {active ? <div className="run-box"><details className="chat-activity">
      <summary title={simple ? 'Details' : 'Tool Calls'}><span className="visually-hidden">{simple ? 'Details' : 'Tool Calls'}</span>
        <span className="run-track"><span className="run-bar" role="progressbar" aria-label={turn.state === 'canceling' ? 'Stopping' : 'Working'}
          {...(plan ? {'aria-valuemin': 0, 'aria-valuemax': plan.total, 'aria-valuenow': plan.done} : {})}>
          {plan && <span className="run-bar-done" style={{width: `${Math.max(8, 100 * plan.done / plan.total)}%`}}/>}
          <span key={pulse} className="run-bar-sweep"/></span>
          {/* Owner 2026-11-17: each tool call drops a tick that stays; many ticks pack closer. */}
          {calls > 0 && <span className="run-ticks" aria-hidden="true">{Array.from({length: calls}, (_, index) =>
            <i key={index} style={{left: `${index * 100 / Math.max(20, calls)}%`}}/>)}</span>}</span>
        {written > 0 && <span className="num run-tokens" title="Tokens the agent has written in this turn">{tokenLabel(written)}</span>}</summary>
      <div className="chat-activity-body">
        <div className="run-box-live">{live}</div>{approvals?.done}{!simple && checks}{backgroundInfo}</div>
    </details>
    <p key={phaseLabel} className="run-status-text" role="status" aria-live="polite"><span className="run-status-dot" aria-hidden="true"/><span>{phaseLabel}</span></p>
    {trailItems.length > 0 && <div className="run-trail">
      {earlierSteps > 0 && <button type="button" className="quiet small-button run-trail-more" onClick={() => setOpenToolCalls(count => count + 1)}>{plural(earlierSteps, 'earlier step')}</button>}
      <ul className="run-trail-list" aria-label="Recent steps">{trailItems.map(item => <li key={item.key} className={`run-trail-row is-${item.status}`}>
        <span className="run-trail-icon" aria-hidden="true">{trailMark(item.status)}</span>
        <span className="run-trail-label">{item.label}</span>
        {item.chip && item.chip !== item.name && <span className="run-trail-chip">{item.chip}</span>}
      </li>)}</ul>
    </div>}
    {plan && planDisplay && <div className="run-plan">
      <p className="run-box-plan num">Plan {plan.done} of {plan.total} done{plan.current ? ` · ${plan.current}` : ''}</p>
      <ul className="run-plan-list" aria-label="Plan steps">
        {planDisplay.hiddenCompleted > 0 && <li className="run-plan-item is-summary"><span className="run-plan-mark" aria-hidden="true">✓</span><span>{plural(planDisplay.hiddenCompleted, 'completed step')}</span></li>}
        {planDisplay.shown.map((item, idx) => <li key={`${idx}-${item.content}`} className={`run-plan-item is-${item.status}`}>
          <span className="run-plan-mark" aria-hidden="true">{item.status === 'completed' ? '✓' : item.status === 'in_progress' ? '●' : '○'}</span>
          <span>{item.content}</span>
        </li>)}
        {planDisplay.hiddenPending > 0 && <li className="run-plan-item is-summary"><span className="run-plan-mark" aria-hidden="true">○</span><span>{plural(planDisplay.hiddenPending, 'more step')}</span></li>}
      </ul>
    </div>}</div> : (!simple && checks)}
    {turn.state === 'unsubmitted' && !turn.sending && uuid(turn.request || '') && <ActionButton offline={offline} action={() => actions.queue(conversation, turn)}>Send now</ActionButton>}
    {approvals?.waiting}
    </div></div>
  </article>;
});

/** Marks the turn that a search result or the catch-up line brought the member to, and puts the focus on it. */
export function focusTurn(turn: HTMLElement) {
  turn.tabIndex = -1;
  turn.classList.add('search-hit');
  turn.focus({preventScroll: true});
  setTimeout(() => turn.classList.remove('search-hit'), 6000);
}
