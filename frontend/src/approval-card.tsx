/* The parts of an approval card that every kind of write shares (ADR 0127). The MCP tool card is open; an
 * extension's write card (docs/editions.md) builds on these parts. */
// The amendment of ADR 0127: an MCP tool write names its connector, not an account.
export type McpDestination = {connector: string; origin: string; revision: number};
/** A proposed write. An extension's write names its destination in its own fields (`D`). */
export type Proposal<D = {}> = {kind?: 'mcp'; nonce: string; revision: number; conversation: string; run: string; state: string; expires_at: number; can_remember: boolean; marked_read?: boolean; unattended?: boolean; bot_version?: string | null;
  payload: {operation: string; arguments: unknown; connector?: string; tool?: string};
  destination: D & Partial<McpDestination>; effect_outcome?: {outcome: string} | null;
  names?: Record<string, {tool: string; name?: string; state?: string}>};
/** A saved approval of an extension's write: the open page keys it by its id, and its entry renders it. */
export type Rule = {id: string};
// A state in words, never the raw value.
export const STATES: Record<string, string> = {approved: 'Approved. Waiting for confirmation.', confirmed: 'Confirmed.',
  denied: 'Declined. No action was taken.', expired: 'Expired without approval. No action was taken.',
  failed: 'Not done. Ask the agent again.', refused: 'Not done. Access ended before it ran. Ask the agent again.',
  attempted: 'Sent. Waiting for the server to answer.'};
// Nothing of the agent's can act on these states after its turn ended.
export const UNSENT_STATES = new Set(['waiting', 'approved']);
export const TURN_ENDED = 'The turn ended, so nothing was sent.';
export const UNKNOWN_RESULT = 'Result unknown. Open the conversation to see what happened before asking again.';
export const rawRequest = (p: Proposal) => <pre>{JSON.stringify(p.payload.arguments, null, 2)}</pre>;
export const RawRequest = ({proposal, label = 'Raw request'}: {proposal: Proposal; label?: string}) =>
  <details className="approval-raw"><summary>{label}</summary>{rawRequest(proposal)}</details>;
// A waiting card says how long it has left; the hook re-renders on its clock every 3 s while a proposal waits.
export function Expiry({at, now}: {at: number; now: number}) {
  const left = Math.max(0, Math.ceil(at - now / 1000));
  return <span className="approval-expiry" title={'Expires at ' + new Date(at * 1000).toLocaleTimeString()}>
    expires in {left < 60 ? `${left} s` : `${Math.round(left / 60)} min`}</span>;
}
export type PendingAction = 'approve' | 'deny' | 'read';
export type CardProps = {proposal: Proposal; now: number; waiting: boolean; ended: boolean; busy: boolean; choices: Map<string, boolean>;
  decide: (approved: boolean, remember?: boolean) => Promise<void>; markRead?: () => Promise<void>; note?: string; pendingAction?: PendingAction | null};
export const Actions = ({busy, decide}: Pick<CardProps, 'busy' | 'decide'>) => <div className="approval-actions">
  <button type="button" disabled={busy} onClick={() => void decide(true)}>Approve</button>
  <button type="button" className="secondary" disabled={busy} onClick={() => void decide(false)}>Deny</button></div>;
