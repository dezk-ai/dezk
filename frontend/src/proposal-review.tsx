// ADR 0155 amendment "Inline confirmation" (owner, 2026-10-23): an Admin assistant proposal card that
// expands in place. Every value it shows comes from the proposal's own review URL as JSON, which the
// server builds from the stored proposal, exactly as it builds the full review page. The model's
// chat text never reaches this card. Confirm and Discard post to the same server views with the page's
// CSRF token; the server repeats every check (typed phrase, expiry and role revision). These are application guards, not a boundary.
import {useEffect, useState} from 'react';
import {extensionText, slotText} from './slots';

export type CardState = 'pending' | 'applied' | 'refused' | 'expired' | 'closed' | 'discarded';
export type Proposal = {title: string; url: string; expires_at: string; after?: number; state?: CardState; subject?: string};
type Row = {label: string; before: string; after: string; before_tools: {name: string; effect: string}[] | null;
  after_tools: {name: string; effect: string}[] | null};
type KeyEntry = {provider: string; provider_label: string; suggested_name: string; required: boolean};
type Review = {title: string; target: string; rows: Row[]; show_before: boolean; reason: string; consequence: string;
  warning: string; delta: string; notice: {title: string; message: string; importance: string; issuer: string; audience: string} | null;
  uncertain: boolean; state: CardState; expires_at: string; message: string; saved: string;
  invited: string[]; links: {email: string; url: string}[]; emailed: string[]; outside: string[]; typed_phrase: string;
  typed_warning: string; key_entry?: KeyEntry | null};

export const TITLES: Record<string, string> = {invite_members: 'Invite members', set_group_models: "Change a group's models",
  set_company_model: 'Change the company model',
  set_member_status: 'Change a member status', set_member_roles: "Change a member's roles", save_group: 'Change a group',
  create_group: 'Create a group', revoke_invitation: 'Revoke an invitation',
  set_connector: 'Change a connector', set_plugin: 'Change a plugin', set_skill_state: 'Change a skill',
  set_network_hosts: 'Change network access',
  create_announcement: 'Create an announcement', edit_announcement: 'Change an announcement',
  cancel_announcement: 'Cancel an announcement', end_announcement: 'End an announcement now',
  set_network_addresses: 'Change group IP endpoint access', set_connector_tools: 'Change enabled connector tools',
  register_connector: 'Add an MCP server', discover_connector_tools: 'Discover the tools of an MCP server',
  add_model: 'Add a company model', apply_model_tuning: 'Apply tuned model settings',
  set_model_limits: 'Change model limits', set_model_status: 'Change model status'};
/** A proposal's title. docs/editions.md (amendment of 2026-11-26): an extension names its own operations
 * as the slot text `proposal.ACTION`; any other operation shows a general title. */
const title = (action: string) => TITLES[action] || slotText(`proposal.${action}`, 'Administrative change');
const STATES: Record<string, string> = {applied: 'Confirmed and applied.', refused: 'Refused. Nothing was changed.',
  expired: 'Expired. Nothing was changed.', discarded: 'Discarded. Nothing was changed.', closed: 'No longer open.'};
// Only the server's own review URLs: a card never fetches or posts anywhere else.
const REVIEW = /^\/company\/assistant\/proposals\/[A-Za-z0-9_-]{1,256}\/$/;

function Values({row, side}: {row: Row; side: 'before' | 'after'}) {
  const tools = side === 'before' ? row.before_tools : row.after_tools;
  if (tools) return <ul className="proposal-tools">{tools.map((tool, index) =>
    <li key={index}><code>{tool.name}</code> <span>{tool.effect}</span></li>)}</ul>;
  return <p>{(side === 'before' ? row.before : row.after) || '—'}</p>;
}

function Preview({review}: {review: Review}) {
  return <>
    {review.target && <p className="proposal-card-target"><strong>{review.target}</strong></p>}
    {review.rows.length > 0 && <div className="proposal-changes">{review.rows.map((row, index) =>
      <section key={index} className="proposal-change" aria-label={row.label}>
        <h2>{row.label}</h2>
        <div className={'proposal-values' + (review.show_before ? ' has-before' : '')}>
          {review.show_before && <div className="proposal-value-before"><h3>Now</h3><Values row={row} side="before"/></div>}
          <div className="proposal-value-after">{review.show_before && <h3>After</h3>}<Values row={row} side="after"/></div>
        </div></section>)}</div>}
    {review.notice && <section className="proposal-notice" aria-label="Announcement preview"><h2>Preview · Company announcement</h2>
      <p className="proposal-notice-title"><strong>{review.notice.title}</strong></p>
      <p className="muted small">Issuer: {review.notice.issuer} · {review.notice.importance} · Audience: {review.notice.audience}</p>
      <p className="proposal-notice-message">{review.notice.message}</p></section>}
    {review.reason && <p className="muted">Reason: {review.reason}</p>}
    {review.delta && <p className="muted">Change to who can reach what: {review.delta}</p>}
    {review.warning && <p className="error" role="note"><strong>Check carefully:</strong> {review.warning}</p>}
    {review.consequence && <p className="muted small">{review.consequence}</p>}
    {review.outside.length > 0 && <p className="proposal-outside muted small" role="note">Prepared after reading content that others wrote: {review.outside.join(', ')}.</p>}
  </>;
}

/** The heading of an applied card. docs/editions.md: an extension may add a flag to the card and name its heading as the
 * text `proposal.done.<flag>`; a card with such a flag set shows that heading in place of "Done.". */
function doneHeading(review: Review): string {
  for (const [field, value] of Object.entries(review)) {
    const heading = value === true ? extensionText(`proposal.done.${field}`) : undefined;
    if (heading) return heading;
  }
  return 'Done.';
}

function Done({review}: {review: Review}) {
  if (review.state !== 'applied') return null;
  return <>
    <p className="proposal-done" role="status"><strong>{doneHeading(review)}</strong>{review.saved && ` ${review.saved}`}</p>
    {review.emailed.length > 0 && <p className="muted">Emailed invitations to {review.emailed.join(', ')}.</p>}
    {review.links.length > 0 && <><p className="muted small">These invitations were not emailed, so send each person their private link. Copy it now; it is shown only once.</p>
      {review.links.map(link => <p key={link.email} className="small proposal-link-email">{link.email}<br/><code>{link.url}</code></p>)}</>}
  </>;
}

/** One proposal card: collapsed by default, expanded in place to review, confirm, or discard. */
export function ProposalCard({proposal, csrf, onChanged}: {proposal: Proposal; csrf: () => string; onChanged?: () => void}) {
  const valid = REVIEW.test(proposal.url);
  const [state, setState] = useState<CardState>(proposal.state || 'pending');
  const [open, setOpen] = useState(false);
  const [review, setReview] = useState<Review | null>(null);
  const [typed, setTyped] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [apiKeyName, setApiKeyName] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { if (proposal.state) setState(current => current === 'pending' ? proposal.state! : current); }, [proposal.state]);
  // UTC, as the review page states it.
  const expires = new Date(proposal.expires_at).toISOString().slice(11, 16) + ' UTC';
  const pending = state === 'pending';

  const take = (next: Review) => {
    setReview(next);
    if (next.key_entry) setApiKeyName(current => current || next.key_entry!.suggested_name);
    if (next.state && next.state !== state) {
      setState(next.state);
      if (next.state !== 'pending') setApiKey('');
      onChanged?.();
    }
  };
  const load = async () => {
    if (!valid) return;
    setError('');
    try {
      const response = await fetch(proposal.url, {credentials: 'same-origin', cache: 'no-store', headers: {Accept: 'application/json'}});
      if (!response.ok) throw new Error();
      take(await response.json() as Review);
    } catch { setError('The proposal could not be loaded. Try again, or open the full review.'); }
  };
  const toggle = () => { const next = !open; setOpen(next); if (next) void load(); };
  const act = async (discard: boolean) => {
    if (!valid || busy) return;
    setBusy(true); setError('');
    try {
      const body = new URLSearchParams();
      if (!discard && review?.key_entry && apiKey.trim()) {
        body.set('api_key', apiKey);
        if (apiKeyName.trim()) body.set('api_key_name', apiKeyName.trim());
      }
      if (!discard && review?.typed_phrase) body.set('typed_confirmation', typed);
      if (discard) setApiKey('');
      const response = await fetch(discard ? `${proposal.url}discard/` : proposal.url, {method: 'POST', credentials: 'same-origin',
        headers: {Accept: 'application/json', 'Content-Type': 'application/x-www-form-urlencoded', 'X-CSRFToken': csrf()}, body});
      const answer = await response.json().catch(() => null) as (Review & {error?: string}) | null;
      if (!answer || !Array.isArray(answer.rows)) { setError(answer?.error || 'The change could not be confirmed. Try again, or open the full review.'); return; }
      take(answer);
      if (!response.ok) setError(answer.message || 'Nothing was changed.');
    } catch { setError('The change could not be confirmed. Try again, or open the full review.'); }
    finally { setBusy(false); }
  };

  const phraseOk = !review?.typed_phrase || typed.trim().toLowerCase() === review.typed_phrase.toLowerCase();
  const keyOk = !review?.key_entry?.required || Boolean(apiKey.trim());
  return <section className={'app-approval-card compact admin-proposal-card' + (pending ? '' : ' done') + (open ? ' open' : '')}
    aria-label="Proposed change">
    <div className="admin-proposal-head">
      <div className="admin-proposal-text">
        <p className="eyebrow">PROPOSED CHANGE</p>
        <p><strong>{title(proposal.title)}</strong>
          {proposal.subject && <span className="proposal-card-subject"> · {proposal.subject}</span>}</p>
        <p className="muted small admin-proposal-state" role="status">{pending
          ? `Nothing changes until you confirm. Expires ${expires}.`
          : STATES[state] || 'No longer open.'}</p>
      </div>
      <div className="app-actions">
        {valid && <button type="button" className={pending && !open ? 'small' : 'secondary small'} aria-expanded={open}
          onClick={toggle}>{open ? 'Hide' : pending ? 'Review' : 'Details'}</button>}
      </div>
    </div>
    {open && <div className="admin-proposal-review">
      {!review && !error && <p className="muted small">Loading…</p>}
      {review && <Preview review={review}/>}
      {review && <Done review={review}/>}
      {review && !pending && review.message && <p className="muted">{review.message}</p>}
      {review && pending && <>
        {review.key_entry && <div className="proposal-key-entry">
          <label>Key name
            <input type="text" value={apiKeyName} maxLength={64} autoComplete="off"
              onChange={event => setApiKeyName(event.target.value)}/></label>
          <label>{review.key_entry.provider_label}
            {review.key_entry.required ? ' (required)' : ' (optional — leave blank to add later in Admin › Models)'}
            <input type="password" value={apiKey} maxLength={4096} autoComplete="new-password" spellCheck={false}
              placeholder="Paste API key" onChange={event => setApiKey(event.target.value)}/></label>
          <p className="muted small">Sent directly to secure key storage on Confirm. It never enters this conversation or assistant history.</p>
        </div>}
        {review.typed_phrase && <label className="proposal-typed-label">
          <span><strong className="proposal-typed-warning">Check carefully:</strong> {review.typed_warning} Type <strong className="proposal-typed-phrase">{review.typed_phrase}</strong> to confirm.</span>
          <input type="text" value={typed} maxLength={100} autoComplete="off" autoCapitalize="off" spellCheck={false}
            placeholder={review.typed_phrase} onChange={event => setTyped(event.target.value)}/></label>}
        <div className="admin-proposal-buttons">
          <button type="button" className="small" disabled={busy || !phraseOk || !keyOk} onClick={() => void act(false)}>Confirm</button>
          <button type="button" className="secondary small" disabled={busy} onClick={() => void act(true)}>Discard</button>
        </div></>}
      {error && <p className="error" role="alert">{error}</p>}
      <p className="small"><a href={proposal.url} target="_blank" rel="noopener noreferrer">Open full review</a></p>
    </div>}
  </section>;
}
