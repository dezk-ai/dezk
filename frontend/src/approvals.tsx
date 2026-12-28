import {Fragment, useEffect, useRef, useState, type ReactNode} from 'react';
import {createPortal} from 'react-dom';
// docs/editions.md (amendment of 2026-11-26): an extension adds the card and the saved approvals of a write that is not an MCP tool
// call through the slot `approval.card` (`data.place` is card or rule). The open server lists MCP tool calls only.
import {placed} from './connections';
import {extensionText, useSlot} from './slots';
import type {ApprovalListData} from './app-types';
import {Actions, Expiry, RawRequest, STATES, TURN_ENDED, UNKNOWN_RESULT, UNSENT_STATES, rawRequest,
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
const ELSEWHERE = 'Your agent asked for this outside this chat, in a background job or another conversation.';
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
      decide={approved => p.kind === 'mcp'
        ? post(panel!.dataset.mcpDecideUrl!, {nonce: p.nonce, revision: p.revision, approved,
          ...(approved && p.can_remember && choices.current.get(p.nonce + ':' + p.revision) ? {remember: true} : {})}, approved ? 'Approved. The agent will continue if it still has permission.' : '',
          'The decision could not be confirmed. Refresh before trying again.')
        : post(panel!.dataset.decideUrl!, decision(p, approved, approved && p.can_remember && !!choices.current.get(p.nonce + ':' + p.revision)),
          approved ? 'Approved. The agent will continue if it still has permission.' : '',
        'The decision could not be confirmed. Refresh before trying again.')}/>;
  // ADR 0316 amendment: a background job or a goal runs in a conversation that no chat opens. Its waiting card shows
  // in the open chat of its agent. An agent version that the page does not know shows in each chat.
  const agent = (p: Proposal) => p.bot_version ? botNames[p.bot_version] : undefined;
  const elsewhere = proposals.filter(p => p.kind === 'mcp' && p.conversation !== conversation && waits(p)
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
// A short scalar argument shares one line with the others ("name value · name value");
// long or multi-line text and objects keep a row each, with their line breaks.
const inline = (value: unknown) => value === null || typeof value === 'number' || typeof value === 'boolean'
  || typeof value === 'string' && value.length <= 40 && !value.includes('\n');
function McpContent({proposal: p}: {proposal: Proposal}) {
  const values = p.payload.arguments as Record<string, unknown> | null;
  if (!values || typeof values !== 'object' || Array.isArray(values)) return rawRequest(p);
  const entries = Object.entries(values);
  const rows = [...entries.filter(([, value]) => inline(value)), ...entries.filter(([, value]) => !inline(value))];
  // A name that a Read tool of the same server found for an identifier; never sent.
  const named = (name: string) => {
    const found = p.names?.[name];
    return found && <span className="approval-arg-name">{found.name
      ? <> · {found.name} <span className="muted small">(name from {found.tool})</span></>
      : <> · <span className="muted small">No name found</span></>}</span>;
  };
  return rows.length ? <dl className="approval-mcp-fields">{rows.map(([name, value]) =>
    <div key={name} className={inline(value) ? 'approval-arg-inline' : 'approval-arg-block'}><dt>{name}</dt>
      <dd>{typeof value === 'string' ? value : JSON.stringify(value, null, 2)}{named(name)}</dd></div>)}</dl>
    : <p className="approval-note">This tool takes no details.</p>;
}
function McpApprovalCard({proposal: p, now, waiting, ended, busy, choices, decide, markRead, note}: CardProps) {
  const key = p.nonce + ':' + p.revision;
  const [remember, setRemember] = useState(choices.get(key) || false);
  const connector = p.payload.connector || p.destination.connector || 'MCP';
  const name = <span className="approval-connector" title={p.destination.origin}>{connector}</span>;
  const outcome = p.effect_outcome?.outcome;
  if (!waiting) return <section className="approval-card approval-card-mcp decided" data-approval={p.nonce} data-kind="mcp">
    <div className="approval-foot"><div className="approval-line"><h3>{p.payload.tool} on {name}</h3><span>{outcome
      ? (MCP_OUTCOMES[outcome] ? 'Result: ' + MCP_OUTCOMES[outcome] : UNKNOWN_RESULT)
      : p.marked_read ? MARKED_READ
      // The end of the turn withdraws a request that waits; a request that the platform refused has an outcome.
      : p.state === 'refused' || ended && UNSENT_STATES.has(p.state) ? TURN_ENDED
      : p.state === 'waiting' ? 'Approval expired. Ask the agent again.' : p.state === 'approved' ? 'Approved. Waiting for the agent to send this request.'
      : STATES[p.state] || UNKNOWN_RESULT}</span></div>
      <RawRequest proposal={p} label="Show raw request"/></div>
  </section>;
  return <section className="approval-card approval-card-mcp" data-approval={p.nonce} data-kind="mcp">
    <div className="approval-head"><h3><span className="approval-needed">Approval needed</span> · {name} wants to run {p.payload.tool}</h3>
      <Expiry at={p.expires_at} now={now}/></div>
    {note && <p className="approval-note">{note}</p>}
    <McpContent proposal={p}/>
    <p className="approval-note">Sends this exact request once, with your connection. The platform cannot check what the server does.</p>
    {/* One remembered approval covers this tool with any details (owner, 2026-11-13). */}
    {p.can_remember && <><label><input type="checkbox" name="remember" checked={remember} disabled={busy} onChange={e => {choices.set(key, e.target.checked); setRemember(e.target.checked);}}/> Always allow {p.payload.tool} on {connector} for this agent</label>
      <p className="approval-note">Later requests can have different details, and they run without asking. Changes to the agent, connection, tool or company rules require approval again.</p></>}
    <div className="approval-foot"><Actions busy={busy} decide={decide}/>
      {markRead && <button type="button" className="secondary approval-mark-read" disabled={busy} onClick={() => void markRead()}
        title="Changes this tool to Read on the Connectors page for everyone in your company">Mark this tool Read</button>}
      <RawRequest proposal={p} label="Show raw request"/></div>
  </section>;
}
function ApprovalCard(props: CardProps) {
  return props.proposal.kind === 'mcp' ? <McpApprovalCard {...props}/> : <>{placed('approval.card', 'card', props)}</>;
}
