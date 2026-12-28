import {Fragment, useEffect, useId, useRef, useState, type ReactNode} from 'react';
import {createPortal} from 'react-dom';
// docs/editions.md (amendment of 2026-11-26): an extension adds the card and the saved approvals of a write that is not an MCP tool
// call through the slot `approval.card` (`data.place` is card or rule). The open server lists MCP tool calls only.
import {placed} from './connections';
import {extensionText, useSlot} from './slots';
import type {ApprovalListData} from './app-types';
import {STATES, TURN_ENDED, UNKNOWN_RESULT, UNSENT_STATES, rawRequest,
  type CardProps, type Proposal, type Rule} from './approval-card';
import {requestServiceProbe} from './service-health';
import {subscribeTurnActive, turnRecentlyActive} from './turn-activity';
import {poll} from './polling';
import {feedAt, onAccountChange, pushing, SAFETY_NET_MS} from './feed';
import {scrollBehavior} from './reduced-motion';

// A remembered MCP tool approval names its connector and tool, not an account destination.
type McpRule = {id: string; kind: 'mcp'; connector: string; tool: string; origin: string; conversation: string; bot_version?: string};
const STATUS_CLEAR_MS = 10_000;
async function listed(url: string | undefined) {
  if (!url) return '';
  const response = await fetch(url, {credentials: 'same-origin', cache: 'no-store'});
  if (!response.ok) throw new Error();
  return response.text();
}
const ELSEWHERE = 'Your agent asked for this in a background job or routine.';
const NO_APPROVALS: {done: ReactNode; waiting: ReactNode} = {done: null, waiting: null};

export function useApprovals(conversation: string, botNames: Record<string, string> = {}, offline = false, botName: string | null = null) {
  const panel = document.getElementById('write-approvals');
  const savedPanel = document.getElementById('saved-write-approvals-container');
  const [proposals, setProposals] = useState<Proposal[]>([]), [rules, setRules] = useState<Rule[]>([]);
  const [mcpRules, setMcpRules] = useState<McpRule[]>([]), [canMarkRead, setCanMarkRead] = useState(false);
  const [status, setStatus] = useState(''), [busy, setBusy] = useState(false), [clock, setClock] = useState(Date.now());
  const locked = useRef(false), fetching = useRef(false), active = useRef(true), last = useRef(''), waiting = useRef(false);
  const choices = useRef(new Map<string, boolean>());
  const failing = useRef(false);
  const decision = useSlot('approval.card').map(entry => (entry.data as ApprovalListData | undefined)?.decision).find(Boolean)
    ?? ((p: Proposal, approved: boolean, remember: boolean) => ({nonce: p.nonce, revision: p.revision, approved, remember}));
  async function refresh() {
    if (!panel || locked.current || fetching.current || document.hidden) return;
    fetching.current = true;
    try {
      // An extension's writes and MCP tool writes have separate lists; one card component shows both.
      const [extended, mcp] = await Promise.all([listed(panel.dataset.listUrl), listed(panel.dataset.mcpListUrl)]);
      if (!active.current) return;
      // An unchanged list sets no state: the conversation does not re-render
      // its turns every poll while nothing waits for a decision.
      const text = extended + '\n' + mcp;
      const fromExtension = extended ? JSON.parse(extended) : {proposals: [], rules: []};
      const fromMcp = mcp ? JSON.parse(mcp) : {proposals: [], rules: []};
      const all: Proposal[] = [...fromExtension.proposals, ...fromMcp.proposals.map((p: Proposal) => ({...p, kind: 'mcp' as const}))];
      if (text !== last.current) {
        last.current = text;
        setProposals(all); setRules(fromExtension.rules || []);
        setMcpRules(fromMcp.rules || []); setCanMarkRead(fromMcp.can_mark_read === true);
        waiting.current = all.some(p => p.state === 'waiting');
        setClock(Date.now());
      }
      failing.current = false;
      setStatus(previous => previous === 'Approvals are temporarily unavailable.' ? '' : previous);
      const retained = new Set(all.map(p => p.nonce + ':' + p.revision));
      for (const key of choices.current.keys()) if (!retained.has(key)) choices.current.delete(key);
    } catch { failing.current = true; if (active.current) {setStatus('Approvals are temporarily unavailable.'); requestServiceProbe();} }
    finally { fetching.current = false; }
  }
  useEffect(() => {
    active.current = true;
    // While the stream pushes, the connector services' 'approvals' notice reads at once
    // and the timer is a 120 s safety net. Without push, every 3 s while a proposal waits, a
    // turn runs (when a bot asks) or the page has just opened, else every 30 s (GUI sweep).
    // A failed read retries every 3 s either way.
    const opened = Date.now();
    const quick = () => failing.current || !pushing() && (waiting.current || turnRecentlyActive()
      || !feedAt() && Date.now() - opened < 60_000);
    const poller = poll(() => {
      // The clock only matters while a proposal waits to expire.
      if (waiting.current) setClock(Date.now());
      return refresh();
    }, {intervalMs: () => quick() ? 3000 : pushing() ? SAFETY_NET_MS : 30_000, wakeOnShow: false, wakeOnFocus: false});
    // A starting turn wakes the poll, and the read after it schedules the quick cadence again.
    const unsubscribe = subscribeTurnActive(running => { if (running) poller.wake(); });
    const unchange = onAccountChange('approvals', () => poller.wake(), 1000);
    const onSignOut = () => {
      active.current = false;
      poller.stop();
      last.current = '';
      setProposals([]); setRules([]); setMcpRules([]);
    };
    window.addEventListener('platform-signed-out', onSignOut);
    return () => {
      active.current = false;
      poller.stop();
      unsubscribe();
      unchange();
      window.removeEventListener('platform-signed-out', onSignOut);
    };
  }, []);
  async function post(url: string, value: unknown, success: string, failure: string, changed?: string) {
    if (locked.current || offline) return;
    locked.current = true; setBusy(true);
    try {
      const response = await fetch(url, {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json',
        'X-CSRFToken': (document.querySelector('#csrf-source input') as HTMLInputElement).value}, body: JSON.stringify(value)});
      if (!response.ok) throw new Error();
      // The success line clears after a while, so it does not stay under a later turn.
      if (active.current) {setStatus(success);
        if (success) setTimeout(() => { if (active.current) setStatus(now => now === success ? '' : now); }, STATUS_CLEAR_MS);}
      if (changed) window.dispatchEvent(new Event(changed));
    } catch { if (active.current) setStatus(failure); }
    finally { locked.current = false; if (active.current) {setBusy(false); await refresh();} }
  }
  // A turn that ended cannot run its proposals, so the card offers no decision.
  const waits = (p: Proposal, ended = false) => !ended && p.state === 'waiting' && clock < p.expires_at * 1000;
  const card = (p: Proposal, ended = false, note?: string) =>
    <ApprovalCard key={p.nonce + ':' + p.revision} proposal={p} now={clock} waiting={waits(p, ended)} ended={ended} busy={busy || offline} choices={choices.current} note={note}
      markRead={p.kind === 'mcp' && canMarkRead && panel!.dataset.mcpMarkReadUrl ? () => post(panel!.dataset.mcpMarkReadUrl!,
        {connector: p.payload.connector || p.destination.connector, tool: p.payload.tool, nonce: p.nonce, revision: p.revision},
        `${p.payload.tool} is now Read: this request and later ones run without an approval.`,
        'The tool could not be changed. Open Connectors and try again.', 'platform:connector-changed') : undefined}
      decide={(approved, remember) => {
        const keep = approved && p.can_remember && (remember ?? !!choices.current.get(p.nonce + ':' + p.revision));
        return p.kind === 'mcp'
          ? post(panel!.dataset.mcpDecideUrl!, {nonce: p.nonce, revision: p.revision, approved,
            ...(keep ? {remember: true} : {})}, approved ? 'Approved. The agent will continue if it still has permission.' : '',
            'The decision could not be confirmed. Refresh before trying again.')
          : post(panel!.dataset.decideUrl!, decision(p, approved, keep),
            approved ? 'Approved. The agent will continue if it still has permission.' : '',
            'The decision could not be confirmed. Refresh before trying again.');
      }}/>;
  // ADR 0316 amendment: a background job or a goal runs in a conversation that no chat opens. Its waiting card shows
  // in the open chat of its agent. An agent version that the page does not know shows in each chat.
  const agent = (p: Proposal) => p.bot_version ? botNames[p.bot_version] : undefined;
  const elsewhere = proposals.filter(p => p.kind === 'mcp' && p.conversation !== conversation && p.unattended === true && waits(p)
    && (!agent(p) || agent(p) === botName));
  return {
    cards(run: string | undefined, ended = false) {
      // Decided cards are one line. The owner (2026-11-25): they go inside the turn's steps arrow,
      // and only a waiting card shows under the answer; it scrolls into view so the member sees what waits.
      const mine = proposals.filter(p => p.conversation === conversation && p.run === run);
      if (!mine.length) return NO_APPROVALS;
      const decided = mine.filter(p => !waits(p, ended));
      return {done: decided.length ? <div className="approval-done">{decided.map(p => card(p, ended))}</div> : null,
        waiting: mine.filter(p => waits(p, ended)).map(p => <InView key={p.nonce + ':' + p.revision}>{card(p, ended)}</InView>)};},
    summary: panel && <>{createPortal(<>{elsewhere.length > 0 && <div className="approval-elsewhere">{elsewhere.map(p => card(p, false, ELSEWHERE))}</div>}
      <p id="write-approvals-status" role="status">{status}</p></>, panel)}{savedPanel && rules.length + mcpRules.length > 0 && createPortal(<details id="saved-write-approvals">
      <summary>Saved approvals <span className="approval-rule-count">{rules.length + mcpRules.length}</span></summary>
      {extensionText('approvals.saved-intro') && <p className="approval-rule-intro">{extensionText('approvals.saved-intro')}</p>}
      <ul id="write-approval-rules">{rules.map(rule => <Fragment key={rule.id}>{placed('approval.card', 'rule', {rule, botNames, disabled: busy || offline,
        forget: () => void post(panel.dataset.forgetUrl!, {rule: rule.id}, 'Saved approval removed. The next matching action will ask again.', 'Removal could not be confirmed. Try again.')})}</Fragment>)}
      {mcpRules.map(rule => <li className="approval-rule approval-rule-mcp" key={rule.id}>
        <div className="approval-rule-heading"><strong>{rule.tool} on {rule.connector}</strong>
          {rule.bot_version && <span>{botNames[rule.bot_version] ? `From ${botNames[rule.bot_version]}` : 'From an earlier agent version'}</span>}</div>
        <p className="approval-rule-note">Runs with any details the agent sends, while the agent, connection, tool and company rules still match.</p>
        <div className="approval-rule-actions">{rule.conversation && <a href={window.location.pathname + window.location.search + '#conversation=' + encodeURIComponent(rule.conversation)}>View conversation</a>}
          <button className="secondary" type="button" disabled={busy || offline} onClick={() => void post(panel.dataset.mcpForgetUrl!, {rule: rule.id}, 'Saved approval removed. The next matching action will ask again.', 'Removal could not be confirmed. Try again.')}>Stop auto-approving</button></div>
      </li>)}</ul></details>, savedPanel)}</>,
  };
}
// A waiting approval scrolls into view when it appears.
function InView({children}: {children: ReactNode}) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => { box.current?.scrollIntoView?.({block: 'nearest', behavior: scrollBehavior()}); }, []);
  return <div ref={box}>{children}</div>;
}
// An MCP server's answer is its own: the platform cannot check what the server did.
const MCP_OUTCOMES: Record<string, string> = {confirmed: 'confirmed. The server reported success.',
  failed: 'not done. The server reported an error, or access ended first. Ask the agent again.'};
// A tool marked Read from its card runs as a Read call, so this card records no result of its own.
const MARKED_READ = 'Marked Read, so it runs without an approval. The agent\u2019s answer shows its result.';
type Tone = 'waiting' | 'success' | 'danger' | 'muted';
type IconKind = 'shield' | 'spinner' | 'check' | 'x' | 'alert';
function ApprovalIcon({kind}: {kind: IconKind}) {
  if (kind === 'spinner') return <svg className="approval-spin" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" aria-hidden="true"><path d="M8 2a6 6 0 1 0 6 6"/></svg>;
  if (kind === 'check') return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M3.5 8.5 6.5 11.5 12.5 4.5"/></svg>;
  if (kind === 'x') return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true"><path d="M4.5 4.5 11.5 11.5M11.5 4.5 4.5 11.5"/></svg>;
  if (kind === 'alert') return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><circle cx="8" cy="8" r="6"/><path d="M8 5v3.5M8 11h.01"/></svg>;
  return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M8 1.75 3 3.75v4c0 3.25 2.15 5.6 5 6.5 2.85-.9 5-3.25 5-6.5v-4L8 1.75Z"/><path d="M8 5.25v3M8 10.5h.01"/></svg>;
}
function ChevronIcon({open}: {open: boolean}) {
  return <svg className={'approval-chevron' + (open ? ' is-open' : '')} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="m4 6 4 4 4-4"/></svg>;
}
function approvalStatus(p: Proposal, ended: boolean, busy: boolean, waiting: boolean, now: number): {tone: Tone; icon: IconKind; badge: string; detail: string; titleAttr?: string} {
  if (waiting) {
    const left = Math.max(0, Math.ceil(p.expires_at - now / 1000));
    return {
      tone: 'waiting',
      icon: busy ? 'spinner' : 'shield',
      badge: `Approval needed · ${left < 60 ? `${left}s` : `${Math.round(left / 60)}m`}`,
      detail: 'Sends this exact request once with your connection.',
      titleAttr: 'Expires at ' + new Date(p.expires_at * 1000).toLocaleTimeString(),
    };
  }
  const outcome = p.effect_outcome?.outcome;
  if (outcome === 'confirmed') return {tone: 'success', icon: 'check', badge: 'Confirmed', detail: 'Result: ' + MCP_OUTCOMES.confirmed};
  if (outcome === 'failed') return {tone: 'danger', icon: 'alert', badge: 'Failed', detail: 'Result: ' + MCP_OUTCOMES.failed};
  if (outcome) return {tone: 'muted', icon: 'alert', badge: 'Unknown', detail: UNKNOWN_RESULT};
  if (p.marked_read) return {tone: 'success', icon: 'check', badge: 'Marked Read', detail: MARKED_READ};
  // The end of the turn withdraws a request that waits; a request that the platform refused has an outcome.
  if (p.state === 'refused' || ended && UNSENT_STATES.has(p.state)) return {tone: 'muted', icon: 'alert', badge: 'Turn ended', detail: TURN_ENDED};
  if (p.state === 'waiting') return {tone: 'muted', icon: 'alert', badge: 'Expired', detail: 'Approval expired. Ask the agent again.'};
  if (p.state === 'approved') return {tone: 'success', icon: 'check', badge: 'Approved', detail: 'Approved. Waiting for the agent to send this request.'};
  if (p.state === 'attempted') return {tone: 'waiting', icon: 'spinner', badge: 'Sending', detail: STATES.attempted};
  if (p.state === 'confirmed') return {tone: 'success', icon: 'check', badge: 'Confirmed', detail: STATES.confirmed};
  if (p.state === 'denied') return {tone: 'danger', icon: 'x', badge: 'Declined', detail: STATES.denied};
  if (p.state === 'expired') return {tone: 'muted', icon: 'alert', badge: 'Expired', detail: STATES.expired};
  if (p.state === 'failed') return {tone: 'danger', icon: 'alert', badge: 'Failed', detail: STATES.failed};
  return {tone: 'muted', icon: 'alert', badge: 'Unknown', detail: UNKNOWN_RESULT};
}
function McpDetails({proposal: p}: {proposal: Proposal}) {
  const [rawOpen, setRawOpen] = useState(false);
  const values = p.payload.arguments;
  const isObject = !!values && typeof values === 'object' && !Array.isArray(values);
  const entries = isObject ? Object.entries(values as Record<string, unknown>) : [];
  // A name that a Read tool of the same server found for an identifier; never sent.
  const named = (name: string) => {
    const found = p.names?.[name];
    return found && <span className="approval-arg-name" title={found.name ? `Name from ${found.tool}` : undefined}>
      {found.name || 'No name found'}
    </span>;
  };
  return <div className="approval-details-panel">
    {isObject ? (entries.length ? <dl className="approval-mcp-fields">{entries.map(([name, value]) =>
      <div key={name} className="approval-arg-row"><dt>{name}</dt>
        <dd><span className="approval-arg-value">{typeof value === 'string' ? value : JSON.stringify(value, null, 2)}</span>{named(name)}</dd></div>)}</dl>
      : <p className="approval-note">This tool takes no details.</p>) : rawRequest(p)}
    <div className="approval-raw">
      <button type="button" className="approval-raw-toggle" aria-expanded={rawOpen} onClick={() => setRawOpen(open => !open)}>
        {rawOpen ? 'Hide raw JSON' : 'Raw JSON'}
      </button>
      {rawOpen && rawRequest(p)}
    </div>
  </div>;
}
function McpApprovalCard({proposal: p, now, waiting, ended, busy, decide, markRead, note}: CardProps) {
  const args = p.payload.arguments;
  const hasArgs = args !== undefined && args !== null && (typeof args !== 'object' || Array.isArray(args) || Object.keys(args).length > 0);
  const [detailsOpen, setDetailsOpen] = useState(waiting && hasArgs);
  const detailsId = useId();
  const prevWaiting = useRef(waiting);
  useEffect(() => {
    if (prevWaiting.current && !waiting) setDetailsOpen(false);
    prevWaiting.current = waiting;
  }, [waiting]);
  const connector = p.payload.connector || p.destination.connector || 'MCP';
  const tool = p.payload.tool || p.payload.operation;
  const status = approvalStatus(p, ended, busy, waiting, now);
  return <section className={'approval-card approval-card-mcp' + (waiting ? '' : ' decided')} data-approval={p.nonce} data-kind="mcp" data-tone={status.tone}>
    <div className="approval-head">
      <div className="approval-icon" data-tone={status.tone}><ApprovalIcon kind={status.icon}/></div>
      <div className="approval-heading-stack">
        <h3 className="approval-title">{waiting ? `Allow ${tool}?` : tool}</h3>
        <div className="approval-subline">
          <span className="approval-connector" title={p.destination.origin}>{connector}.{tool}</span>
          {note && <span className="approval-context-pill" title={note}>Background task</span>}
        </div>
        {!waiting && <span className="approval-status-detail">{status.detail}</span>}
      </div>
      <div className="approval-head-end">
        <span className="approval-badge" data-tone={status.tone} title={status.titleAttr}>{status.badge}</span>
        {!waiting && <button type="button" className="approval-details-toggle" aria-expanded={detailsOpen} aria-controls={detailsId} onClick={() => setDetailsOpen(open => !open)}>
          <span>{detailsOpen ? 'Hide details' : 'View details'}</span><ChevronIcon open={detailsOpen}/>
        </button>}
      </div>
    </div>
    {waiting && <div className="approval-meta-row">
      <p className="approval-desc" title="The platform cannot check what the server does.">{status.detail}</p>
      <button type="button" className="approval-details-toggle" aria-expanded={detailsOpen} aria-controls={detailsId} onClick={() => setDetailsOpen(open => !open)}>
        <span>{detailsOpen ? 'Hide details' : 'View details'}</span><ChevronIcon open={detailsOpen}/>
      </button>
    </div>}
    {detailsOpen && <div id={detailsId} className="approval-details-wrap"><McpDetails proposal={p}/></div>}
    {waiting && <div className="approval-actions">
      <button type="button" className="approval-btn approval-btn-primary" disabled={busy} onClick={() => void decide(true, false)}>Allow once</button>
      {/* One remembered approval covers this tool with any details (owner, 2026-11-13). */}
      {p.can_remember && <button type="button" className="approval-btn approval-btn-secondary" disabled={busy}
        title={`Later requests to ${tool} on ${connector} for this agent can have different details and run without asking. Changes to the agent, connection, tool or company rules require approval again.`}
        onClick={() => void decide(true, true)}>Always allow</button>}
      <button type="button" className="approval-btn approval-btn-ghost" disabled={busy} onClick={() => void decide(false)}>Deny</button>
      {markRead && <button type="button" className="approval-btn approval-btn-subtle approval-mark-read" disabled={busy}
        title="Changes this tool to Read on the Connectors page for everyone in your company"
        onClick={() => void markRead()}>Mark as Read</button>}
    </div>}
  </section>;
}
function ApprovalCard(props: CardProps) {
  return props.proposal.kind === 'mcp' ? <McpApprovalCard {...props}/> : <>{placed('approval.card', 'card', props)}</>;
}
