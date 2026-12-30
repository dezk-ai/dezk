/* ADR 0052 amendment 2026-10-08: a bot's proposal of new instructions for itself,
 * or a proposal to create a new agent, answered where it was made. The owner sees
 * the exact text; nothing changes until they approve. Once closed the card says so. */
import {useEffect, useState} from 'react';
import {BotIcon} from './bot-icon';

export type Proposal = {id: string; bot: string; name: string; state: string; current: string; proposed: string;
  reason: string; applied_version: string | null; kind?: 'instructions' | 'create';
  proposed_name?: string; icon?: string | null; created_bot?: string | null; created_name?: string | null};
export type ProposalActions = {
  proposal: (id: string) => Promise<Proposal>;
  decideProposal: (id: string, decision: 'approve' | 'decline') => Promise<Proposal>;
  openBot?: (id: string) => void;
};

const CLOSED: Record<string, string> = {
  approved: 'Applied. The agent uses these instructions from its next turn.',
  declined: 'Declined. The instructions are unchanged.',
  superseded: 'Replaced by a newer proposal.',
  expired: 'This proposal expired.',
  stale: 'The agent was edited since this proposal, so it can no longer apply.',
};

const CREATE_CLOSED: Record<string, string> = {
  declined: 'Declined. No agent was created.',
  expired: 'This proposal expired.',
  stale: 'This proposal can no longer be applied.',
};

export function InstructionProposalCard({id, actions}: {id: string; actions: ProposalActions}) {
  const [data, setData] = useState<Proposal | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    let live = true;
    actions.proposal(id).then(value => { if (live) setData(value); })
      .catch(() => { if (live) setError('The proposal could not be loaded.'); });
    return () => { live = false; };
  }, [id, actions]);
  async function decide(decision: 'approve' | 'decline') {
    setBusy(true); setError('');
    try { setData(await actions.decideProposal(id, decision)); }
    catch (cause) { setError(String((cause as Error)?.message || 'The change could not be confirmed.')); }
    finally { setBusy(false); }
  }
  if (!data) return error ? <section className="app-approval-card"><p className="muted small">{error}</p></section> : null;
  if (data.kind === 'create') {
    const label = data.created_name || data.proposed_name || 'New agent';
    if (data.state !== 'pending') {
      const closedText = data.state === 'approved'
        ? `Created ${label}.`
        : (CREATE_CLOSED[data.state] || 'This proposal is closed.');
      return <section className="app-approval-card compact" aria-label="New agent proposal">
        <p><strong>{label}</strong>: {closedText}</p>
        {data.state === 'approved' && data.created_bot && actions.openBot && (
          <div className="app-actions">
            <button type="button" className="secondary" onClick={() => actions.openBot?.(data.created_bot!)}>Open agent</button>
          </div>
        )}
      </section>;
    }
    return <section className="app-approval-card bot-proposal" aria-label="New agent proposal">
      <p className="eyebrow">CREATE NEW AGENT</p>
      <p>
        <span className="bot-proposal-icon" aria-hidden="true"><BotIcon icon={data.icon} name={label}/></span>{' '}
        <strong>{label}</strong>{data.reason ? <>: {data.reason}</> : '.'}
      </p>
      <p className="muted small">Proposed by {data.name}. Standing instructions below apply exactly as written.</p>
      <pre className="proposal-text">{data.proposed || '(no instructions)'}</pre>
      <div className="app-actions">
        <button type="button" disabled={busy} onClick={() => void decide('approve')}>Create agent</button>
        <button type="button" className="secondary" disabled={busy} onClick={() => void decide('decline')}>Decline</button>
      </div>
      {error && <p className="security-message error" role="alert">{error}</p>}
    </section>;
  }
  if (data.state !== 'pending') return <section className="app-approval-card compact" aria-label="Instruction proposal">
    <p><strong>{data.name}</strong>: {CLOSED[data.state] || 'This proposal is closed.'}</p>
  </section>;
  return <section className="app-approval-card bot-proposal" aria-label="Instruction proposal">
    <p className="eyebrow">CHANGE THIS AGENT'S INSTRUCTIONS</p>
    <p><strong>{data.name}</strong> proposes new instructions{data.reason ? <>: {data.reason}</> : '.'}</p>
    <details><summary>Current instructions</summary><pre className="proposal-text">{data.current || '(none)'}</pre></details>
    <p className="muted small">Proposed instructions, applied exactly as written. Tools and model do not change.</p>
    <pre className="proposal-text">{data.proposed}</pre>
    <div className="app-actions">
      <button type="button" disabled={busy} onClick={() => void decide('approve')}>Apply</button>
      <button type="button" className="secondary" disabled={busy} onClick={() => void decide('decline')}>Decline</button>
    </div>
    {error && <p className="security-message error" role="alert">{error}</p>}
  </section>;
}
